"""Capture an Amazon Lex V2 release and commit its export to GitHub.

The function is invoked by an EventBridge rule for CreateBotAlias and
UpdateBotAlias CloudTrail events. It exports the configured bot version, stores
an encrypted audit copy in Amazon S3, normalizes the Lex JSON, and atomically
replaces the configured bot-definition subtree in GitHub.

The deployment package uses only the Python standard library and the boto3
version supplied by the AWS Lambda Python runtime.
"""

from __future__ import annotations

import base64
import io
import json
import logging
import os
from pathlib import PurePosixPath
import stat
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

logger = logging.getLogger()
logger.setLevel(logging.INFO)

VOLATILE_KEYS = {
    "creationDateTime",
    "lastUpdatedDateTime",
    "lastBuildSubmittedDateTime",
    "botLocaleHistoryEvents",
}

SUPPORTED_EVENT_NAMES = {"CreateBotAlias", "UpdateBotAlias"}
DEFAULT_MAX_EXPORT_BYTES = 50 * 1024 * 1024
DEFAULT_MAX_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
DEFAULT_MAX_ARCHIVE_FILES = 10_000
HTTP_TIMEOUT_SECONDS = 30


def handler(event, context):
    """Export the approved Lex bot version and commit it to GitHub."""
    # Import lazily so pure helper functions can be unit tested without boto3.
    import boto3

    expected_bot_id = _required_env("EXPECTED_BOT_ID")
    expected_alias_name = os.environ.get("EXPECTED_ALIAS_NAME", "live")
    export_bucket = _required_env("EXPORT_BUCKET")
    github_secret = _required_env("GITHUB_SECRET_ARN")
    github_branch = os.environ.get("GITHUB_BRANCH", "dev01")
    repo_bot_dir = _validate_repo_dir(
        os.environ.get("REPO_BOT_DIR", "bot-definition")
    )

    bot_id, bot_version, alias_name = parse_release_event(
        event,
        expected_bot_id=expected_bot_id,
        expected_alias_name=expected_alias_name,
    )
    logger.info(
        "Capturing Lex release eventId=%s botId=%s botVersion=%s alias=%s",
        event.get("id", "unknown"),
        bot_id,
        bot_version,
        alias_name,
    )

    lex = boto3.client("lexv2-models")
    s3 = boto3.client("s3")
    secrets = boto3.client("secretsmanager")

    export = lex.create_export(
        resourceSpecification={
            "botExportSpecification": {
                "botId": bot_id,
                "botVersion": bot_version,
            }
        },
        fileFormat="LexJson",
    )
    export_id = export["exportId"]
    download_url = wait_for_export(lex, export_id, context)
    zip_bytes = download_export(download_url)

    s3_key = f"exports/{bot_id}/v{bot_version}/{export_id}.zip"
    s3.put_object(
        Bucket=export_bucket,
        Key=s3_key,
        Body=zip_bytes,
        ContentType="application/zip",
        ServerSideEncryption="AES256",
        Metadata={
            "bot-id": bot_id,
            "bot-version": bot_version,
            "export-id": export_id,
        },
    )
    logger.info("Stored raw export at s3://%s/%s", export_bucket, s3_key)

    files = unpack_export(zip_bytes, repo_bot_dir=repo_bot_dir)
    bot_name = lex.describe_bot(botId=bot_id)["botName"]
    commit_message = (
        f"Export {bot_name} v{bot_version} "
        f"(alias: {alias_name}, exportId: {export_id})"
    )

    config = load_github_config(secrets, github_secret)
    commit_sha = push_to_github(
        files,
        message=commit_message,
        branch=github_branch,
        repo_bot_dir=repo_bot_dir,
        token=config["token"],
        repository=config["repo"],
    )
    logger.info("GitHub commit %s updated branch %s", commit_sha, github_branch)

    return {
        "exportId": export_id,
        "s3Key": s3_key,
        "commit": commit_sha,
        "fileCount": len(files),
    }


def _required_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"Required environment variable {name} is not set")
    return value


def parse_release_event(
    event: dict,
    *,
    expected_bot_id: str,
    expected_alias_name: str,
) -> tuple[str, str, str]:
    """Validate a CloudTrail-backed Lex alias event and return its release."""
    detail = event.get("detail") or {}
    parameters = detail.get("requestParameters") or {}
    event_name = detail.get("eventName")
    event_source = detail.get("eventSource")
    bot_id = parameters.get("botId")
    bot_version = parameters.get("botVersion")
    alias_name = parameters.get("botAliasName")

    if event_source != "lex.amazonaws.com" or event_name not in SUPPORTED_EVENT_NAMES:
        raise ValueError("Event is not a supported Amazon Lex alias update")
    if bot_id != expected_bot_id:
        raise ValueError("Event botId does not match EXPECTED_BOT_ID")
    if alias_name != expected_alias_name:
        raise ValueError("Event alias does not match EXPECTED_ALIAS_NAME")
    if not bot_version or bot_version == "DRAFT":
        raise ValueError("Promotion alias must point to a numbered bot version")

    return bot_id, str(bot_version), alias_name


def wait_for_export(lex, export_id: str, context, timeout_seconds: int = 480) -> str:
    """Wait for a Lex export and return its presigned download URL."""
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if context and context.get_remaining_time_in_millis() < 30_000:
            raise TimeoutError("Lambda timeout is too close to continue export polling")

        described = lex.describe_export(exportId=export_id)
        status = described["exportStatus"]
        if status == "Completed":
            return described["downloadUrl"]
        if status == "Failed":
            raise RuntimeError(
                f"Lex export {export_id} failed: "
                f"{described.get('failureReasons', [])}"
            )
        if status not in {"InProgress", "Starting"}:
            raise RuntimeError(f"Lex export {export_id} entered status {status}")
        time.sleep(5)

    raise TimeoutError(f"Lex export {export_id} did not complete within the limit")


def download_export(download_url: str) -> bytes:
    """Download an export with a timeout and a bounded response size."""
    parsed_url = urllib.parse.urlparse(download_url)
    if (
        parsed_url.scheme != "https"
        or not parsed_url.hostname
        or parsed_url.username
        or parsed_url.password
    ):
        raise ValueError("Lex export URL must be an HTTPS URL without user info")

    max_bytes = int(os.environ.get("MAX_EXPORT_BYTES", DEFAULT_MAX_EXPORT_BYTES))
    request = urllib.request.Request(
        download_url,
        headers={"User-Agent": "lex-gitops-export-lambda"},
    )
    # The URL scheme and authority were validated immediately above.
    with urllib.request.urlopen(  # nosec B310
        request,
        timeout=HTTP_TIMEOUT_SECONDS,
    ) as response:
        content_length = response.headers.get("Content-Length")
        if content_length and int(content_length) > max_bytes:
            raise ValueError("Lex export exceeds MAX_EXPORT_BYTES")
        content = response.read(max_bytes + 1)

    if len(content) > max_bytes:
        raise ValueError("Lex export exceeds MAX_EXPORT_BYTES")
    return content


def _validate_repo_dir(value: str) -> str:
    path = PurePosixPath(value)
    if (
        not value
        or value.startswith("/")
        or "\\" in value
        or any(part in {"", ".", ".."} for part in value.split("/"))
    ):
        raise ValueError("REPO_BOT_DIR must be a safe relative repository path")
    return path.as_posix().rstrip("/")


def _validate_archive_name(name: str) -> str:
    if not name or name.startswith("/") or "\\" in name or "\x00" in name:
        raise ValueError(f"Unsafe archive path: {name!r}")
    if any(part in {"", ".", ".."} for part in name.split("/")):
        raise ValueError(f"Unsafe archive path: {name!r}")
    return PurePosixPath(name).as_posix()


def unpack_export(zip_bytes: bytes, *, repo_bot_dir: str) -> dict[str, bytes]:
    """Validate, normalize, and map a Lex export into repository paths."""
    max_files = int(os.environ.get("MAX_ARCHIVE_FILES", DEFAULT_MAX_ARCHIVE_FILES))
    max_uncompressed = int(
        os.environ.get(
            "MAX_UNCOMPRESSED_BYTES",
            DEFAULT_MAX_UNCOMPRESSED_BYTES,
        )
    )

    files: dict[str, bytes] = {}
    seen_names: set[str] = set()
    total_uncompressed = 0

    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
        members = [member for member in archive.infolist() if not member.is_dir()]
        if len(members) > max_files:
            raise ValueError("Lex export contains too many files")

        for member in members:
            name = _validate_archive_name(member.filename)
            if name in seen_names:
                raise ValueError(f"Lex export contains duplicate path {name!r}")
            seen_names.add(name)

            file_type = (member.external_attr >> 16) & 0o170000
            if file_type == stat.S_IFLNK:
                raise ValueError(f"Lex export contains a symbolic link: {name!r}")
            if member.flag_bits & 0x1:
                raise ValueError(f"Lex export contains an encrypted entry: {name!r}")

            total_uncompressed += member.file_size
            if total_uncompressed > max_uncompressed:
                raise ValueError("Lex export exceeds MAX_UNCOMPRESSED_BYTES")

            content = archive.read(member)
            if name.endswith(".json"):
                content = normalize_json(content)
            files[f"{repo_bot_dir}/{name}"] = content

    if f"{repo_bot_dir}/Manifest.json" not in files:
        raise ValueError("Lex export is missing Manifest.json at its root")
    return files


def normalize_json(raw: bytes) -> bytes:
    """Sort keys and strip volatile metadata for stable, reviewable diffs."""
    data = json.loads(raw)
    cleaned = strip_volatile(data)
    return (json.dumps(cleaned, indent=2, sort_keys=True) + "\n").encode()


def strip_volatile(node):
    if isinstance(node, dict):
        return {
            key: strip_volatile(value)
            for key, value in node.items()
            if key not in VOLATILE_KEYS
        }
    if isinstance(node, list):
        return [strip_volatile(value) for value in node]
    return node


def load_github_config(secrets_client, secret_arn: str) -> dict[str, str]:
    """Load and validate the fine-grained GitHub token configuration."""
    secret = secrets_client.get_secret_value(SecretId=secret_arn)["SecretString"]
    config = json.loads(secret)
    token = str(config.get("token", ""))
    repository = str(config.get("repo", ""))
    if not token:
        raise RuntimeError("GitHub token is not configured")
    if repository.count("/") != 1 or any(
        not component for component in repository.split("/")
    ):
        raise ValueError("GitHub repository must use the owner/name form")
    return {"token": token, "repo": repository}


def _tree_deletions(
    existing_paths: set[str],
    new_paths: set[str],
    repo_bot_dir: str,
) -> list[dict]:
    """Return Git tree entries that remove stale bot-definition files."""
    prefix = f"{repo_bot_dir}/"
    return [
        {"path": path, "mode": "100644", "type": "blob", "sha": None}
        for path in sorted(existing_paths - new_paths)
        if path.startswith(prefix)
    ]


def push_to_github(
    files: dict[str, bytes],
    *,
    message: str,
    branch: str,
    repo_bot_dir: str,
    token: str,
    repository: str,
) -> str:
    """Atomically replace the bot subtree using the GitHub Git Data API."""
    api = f"https://api.github.com/repos/{repository}"

    def github(path: str, payload=None, method: str | None = None):
        data = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(
            f"{api}{path}",
            data=data,
            method=method or ("POST" if payload is not None else "GET"),
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "lex-gitops-export-lambda",
            },
        )
        try:
            # The request host is fixed to https://api.github.com above.
            with urllib.request.urlopen(  # nosec B310
                request,
                timeout=HTTP_TIMEOUT_SECONDS,
            ) as response:
                body = response.read()
                return json.loads(body) if body else {}
        except urllib.error.HTTPError as error:
            body = error.read(2_048).decode("utf-8", errors="replace")
            raise RuntimeError(
                f"GitHub API {request.method} {path} failed "
                f"with HTTP {error.code}: {body}"
            ) from error

    encoded_branch = urllib.parse.quote(branch, safe="/")
    reference = github(f"/git/ref/heads/{encoded_branch}")
    base_commit_sha = reference["object"]["sha"]
    base_tree_sha = github(f"/git/commits/{base_commit_sha}")["tree"]["sha"]

    current_tree = github(f"/git/trees/{base_tree_sha}?recursive=1")
    if current_tree.get("truncated"):
        raise RuntimeError("GitHub returned a truncated repository tree")
    existing_paths = {
        entry["path"]
        for entry in current_tree.get("tree", [])
        if entry.get("type") == "blob"
    }

    tree_entries = _tree_deletions(
        existing_paths,
        set(files),
        repo_bot_dir,
    )
    for path, content in sorted(files.items()):
        blob = github(
            "/git/blobs",
            {
                "content": base64.b64encode(content).decode("ascii"),
                "encoding": "base64",
            },
        )
        tree_entries.append(
            {
                "path": path,
                "mode": "100644",
                "type": "blob",
                "sha": blob["sha"],
            }
        )

    tree = github(
        "/git/trees",
        {"base_tree": base_tree_sha, "tree": tree_entries},
    )
    if tree["sha"] == base_tree_sha:
        logger.info("Export matches the current Git tree; no commit required")
        return base_commit_sha

    commit = github(
        "/git/commits",
        {
            "message": message,
            "tree": tree["sha"],
            "parents": [base_commit_sha],
        },
    )
    github(
        f"/git/refs/heads/{encoded_branch}",
        {"sha": commit["sha"], "force": False},
        method="PATCH",
    )
    return commit["sha"]
