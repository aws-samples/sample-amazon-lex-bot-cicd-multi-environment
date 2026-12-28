# GitOps for Amazon Lex: Auditable promotion across environments

This sample demonstrates how to export an Amazon Lex V2 bot after a deliberate
alias update, review the plain JSON definition in GitHub, and promote the same
definition through multiple AWS accounts with pull requests, GitHub Actions,
OpenID Connect (OIDC), Amazon S3, and AWS CloudFormation.

> **Sample code notice**
>
> This is sample code for non-production use. Work with your security and legal
> teams to meet your organization's security, regulatory, and compliance
> requirements before deployment. Do not use customer data, personally
> identifiable information, protected health information, credentials, or
> production conversation data with this sample.

## How it works

![Architecture: a development account exports the Lex bot to GitHub on a live alias update; a pull request gate promotes the JSON definition; GitHub Actions assumes an OIDC role in each target account and deploys the bot with CloudFormation](architecture.jpg)

The numbers below match the diagram. The Region shown (`ap-southeast-2`) is an
example; the templates take the Region as a parameter.

**Development account**

1. A developer points the bot's `live` alias at a numbered Lex version.
2. AWS CloudTrail records the `CreateBotAlias` or `UpdateBotAlias` call.
3. An Amazon EventBridge rule matches that event for the configured bot ID and
   alias.
4. The capture AWS Lambda function (Python 3.12) exports the bot, stores the raw
   archive in a private, versioned Amazon S3 bucket, validates and normalizes
   the JSON, and reads a fine-grained GitHub token from AWS Secrets Manager.

**GitHub (system of record)**

5. The Lambda atomically replaces `bot-definition/` on the `dev01` branch and
   removes files that no longer exist in the export.
6. A pull request promotes the definition one environment at a time:
   `dev01 -> tst01 -> tst02 -> tst03 -> prod`. Reviewers see a plain JSON diff.
7. Merging into an environment branch runs the GitHub Actions workflow, which
   waits for that environment's deployment approval.

**Target environment account** (repeated for each environment)

8. The workflow exchanges a GitHub OIDC token for short-lived credentials on a
   role that trusts only that exact repository and environment.
9. The reviewed definition is packaged and uploaded as a versioned S3 object.
10. CloudFormation imports the bot from that exact object version, creates an
    immutable bot version, and points the `live` alias at it.
11. A smoke test confirms the alias serves the expected intent and version.

The exported JSON is the reviewable source of truth. The raw Lex archive remains
in a private, versioned S3 bucket for troubleshooting and audit evidence.

## Repository contents

```text
.github/
  dependabot.yml                 GitHub Actions dependency updates
  workflows/promote.yml          OIDC deployment workflow
architecture.jpg                 Architecture diagram referenced above
bot-definition/                  Synthetic sample Lex export
cfn/
  capture-lambda.yml             EventBridge, Lambda, role, logs, and failure queue
  github-deploy-role.yml         Tag-scoped, exact-subject role for one target environment
  github-oidc-provider.yml       GitHub OIDC provider, deployed once per account
  lex-bot.yml                    Lex bot, immutable version, and live alias
  s3-buckets.yml                 Private versioned import, export, and access-log buckets
docs/THREAT_MODEL.md             Threat model, open risks, and evidence checklist
lambda/export_handler.py         Export, validation, normalization, and Git commit
scripts/teardown.sh              Confirmed cleanup helper
tests/test_export_handler.py     Unit tests for security-sensitive helpers
```

## Security properties

- No long-lived AWS access keys are stored in GitHub. Deployments exchange a
  GitHub OIDC token for short-lived AWS credentials.
- Every target account uses a separate role with an exact repository and
  GitHub-environment subject. Wildcard repository trust is not supported.
- The GitHub deployment role has no Lex or IAM write permissions. It uploads
  the import archive, drives one CloudFormation stack through a separate
  CloudFormation execution role, and runs the smoke test.
- The CloudFormation execution role can act only on Lex bots and aliases
  tagged `Project=lex-gitops-promotion` and `Environment=<its environment>`,
  and the capture Lambda can export only the configured bot ID.
- Third-party GitHub Actions are pinned to full commit SHAs. The release tag
  sits in a comment on the same `uses:` line, so Dependabot updates the tag
  and the SHA together.
- S3 Block Public Access, bucket-owner enforcement, versioning, encryption at
  rest, server access logging, and TLS-only bucket policies are enabled.
- The capture path validates the expected bot ID and alias in both EventBridge
  and Lambda.
- Export archives are bounded and checked for traversal, symbolic links,
  duplicate names, encryption, and a root `Manifest.json`.
- A failed GitHub commit fails the Lambda invocation and is retained through
  retry and dead-letter mechanisms.
- Files removed from Lex are also removed from the Git tree, preventing stale
  intents and slots from surviving a promotion.

Read [`docs/THREAT_MODEL.md`](docs/THREAT_MODEL.md) before adapting the sample.

## Prerequisites

- One development AWS account and one target account per environment. You can
  reduce the number of target accounts for a smaller demonstration.
- Amazon Lex V2 and CloudTrail write-management events in one AWS Region.
- A GitHub repository you control. Do not configure the capture Lambda to write
  to the upstream sample repository.
- GitHub environments named `tst01`, `tst02`, `tst03`, and `prod`, or matching
  names chosen for your implementation.
- AWS CLI v2, `zip`, `unzip`, `jq`, and Python 3.12 for local validation.
- Permission to create AWS Identity and Access Management (IAM), AWS Lambda,
  Amazon EventBridge, Amazon Simple Queue Service (Amazon SQS), Amazon S3,
  AWS Secrets Manager, AWS CloudFormation, and Amazon Lex resources in
  non-production AWS accounts.

All commands below must use credentials for the account explicitly identified
by the step. Start with sandbox accounts and least-privilege credentials.

## 1. Prepare your GitHub repository

Create these long-lived branches from the reviewed initial commit:

```text
dev01 -> tst01 -> tst02 -> tst03 -> prod
```

Protect each target branch so changes require a pull request and at least one
independent approval. Disable force pushes and branch deletion.

Create matching GitHub environments for the target branches. For every
environment:

- Require an independent deployment reviewer.
- Allow deployments only from the matching protected branch.
- Add these environment variables after creating the AWS resources:
  - `AWS_REGION`
  - `IMPORT_BUCKET`
  - `DEPLOY_ROLE_ARN`
  - `CFN_EXECUTION_ROLE_ARN`
  - `PERMISSIONS_BOUNDARY_ARN` (optional; see step 3)

The capture Lambda writes only to `dev01`. Configure that branch to permit the
fine-grained token or GitHub App used by the Lambda.

## 2. Create private artifact buckets

Deploy the bucket template in the development and each target account:

```bash
aws cloudformation deploy \
  --stack-name lex-gitops-buckets \
  --template-file cfn/s3-buckets.yml \
  --region <aws-region>
```

Read the generated names:

```bash
aws cloudformation describe-stacks \
  --stack-name lex-gitops-buckets \
  --region <aws-region> \
  --query 'Stacks[0].Outputs' \
  --output table
```

The development account uses `ExportBucketName`. Each target account uses its
own `ImportBucketName`.

## 3. Configure GitHub OIDC in each target account

If `token.actions.githubusercontent.com` is not already an IAM OIDC provider in
the account, deploy it once:

```bash
aws cloudformation deploy \
  --stack-name github-actions-oidc-provider \
  --template-file cfn/github-oidc-provider.yml \
  --capabilities CAPABILITY_IAM \
  --region <aws-region>
```

Use the existing or newly created provider ARN when deploying the role for that
environment.

GitHub uses one of these exact subject forms:

```text
repo:OWNER/REPOSITORY:environment:tst01
repo:OWNER@OWNER_ID/REPOSITORY@REPOSITORY_ID:environment:tst01
```

Determine which form your repository emits. Do not configure both and do not
replace the environment with `*`.

Deploy the roles in each target account, substituting the account's
environment and import bucket:

```bash
aws cloudformation deploy \
  --stack-name lex-gitops-github-role \
  --template-file cfn/github-deploy-role.yml \
  --capabilities CAPABILITY_IAM \
  --parameter-overrides \
    GitHubOidcProviderArn='<provider-arn>' \
    GitHubSubject='repo:OWNER/REPOSITORY:environment:tst01' \
    EnvironmentName='tst01' \
    ImportBucket='<target-import-bucket>' \
  --region <aws-region>
```

The stack creates two roles:

- **GitHub deployment role** (`RoleArn` output). GitHub Actions assumes it
  through OIDC. It can upload to `imports/<EnvironmentName>/` in the import
  bucket, create and execute change sets for the `lexbot-<EnvironmentName>`
  stack, pass the execution role to CloudFormation, and run the smoke test. It
  has no Lex or IAM write permissions, and every stack change must name the
  execution role.
- **CloudFormation execution role** (`ExecutionRoleArn` output). Only
  CloudFormation can assume it. It holds the Lex and IAM permissions that the
  `lexbot-<EnvironmentName>` stack needs.

Store the outputs in the matching GitHub environment: `RoleArn` as
`DEPLOY_ROLE_ARN` and `ExecutionRoleArn` as `CFN_EXECUTION_ROLE_ARN`. Store
the target bucket and Region as `IMPORT_BUCKET` and `AWS_REGION`.

The execution role's Lex permissions are scoped by resource tags rather than
by bot ID, because the bot does not exist until the first deployment:

- Creating the bot and its aliases requires the request to carry
  `Project=lex-gitops-promotion` and `Environment=<EnvironmentName>` tags.
- Every later action on the bot or its aliases requires those same tags on the
  resource.
- Import plumbing that has no Lex resource type (`CreateUploadUrl`, `ListBots`,
  and `ListImports`) is limited to the deployment Region. `DescribeImport` and
  `DeleteImport` are covered by the tag conditions above.

A permission that is constrained only by request tags would also let its
holder add this environment's tags to an existing bot or alias, such as an
Amazon Connect bot in the same account, and then manage it. That is why those
permissions sit on the execution role and not on the role GitHub assumes: the
workflow can change Lex only through the `lexbot-<EnvironmentName>` stack.

`cfn/lex-bot.yml` applies these tags, and the workflow passes the branch name
as `EnvName`, so the stack's `EnvName` must equal the role's `EnvironmentName`.
Deploying with a different environment name, or removing the tags from the
template, fails authorization by design. Review the remaining Region-scoped
statement with IAM Access Analyzer and your security team.

To require an IAM permissions boundary on the Lex runtime role, pass the
boundary policy ARN as `RuntimeRolePermissionsBoundaryArn` when you deploy this
stack, and store the same ARN as `PERMISSIONS_BOUNDARY_ARN` in the GitHub
environment. The execution role can then create the runtime role only with
exactly that boundary, and it cannot remove a boundary. Without this
parameter, the runtime role is created without a boundary.

If you deployed an earlier version of this sample, update this stack and add
`CFN_EXECUTION_ROLE_ARN` to the GitHub environment before the next promotion.
The workflow fails its configuration check until the variable is set.

## 4. Deploy the capture path in the development account

### Create the GitHub credential

Use a short-lived, fine-grained GitHub token limited to the destination
repository and `Contents: read and write`. Set an expiration date and a rotation
owner. A GitHub App installation token is preferable for a long-lived
production implementation.

Store the token and repository name in Secrets Manager without putting the
secret value in source control or shell history:

```json
{"token":"<fine-grained-token>","repo":"OWNER/REPOSITORY"}
```

Record the secret ARN for the stack parameters.

### Package the Lambda

```bash
mkdir -p build
zip -j build/export_handler.zip lambda/export_handler.py
aws s3 cp build/export_handler.zip \
  s3://<development-export-bucket>/lambda/export_handler.zip \
  --region <aws-region>
```

### Deploy the capture stack

Create a numbered bot version and point the configured development alias at it.
Then deploy:

```bash
aws cloudformation deploy \
  --stack-name lex-gitops-capture \
  --template-file cfn/capture-lambda.yml \
  --capabilities CAPABILITY_IAM \
  --parameter-overrides \
    CodeS3Bucket='<development-export-bucket>' \
    CodeS3Key='lambda/export_handler.zip' \
    ExportBucket='<development-export-bucket>' \
    GitHubSecretArn='<secret-arn>' \
    GitBranch='dev01' \
    ExpectedBotId='<development-bot-id>' \
    ExpectedAliasName='live' \
  --region <aws-region>
```

The EventBridge rule relies on CloudTrail write-management events in the same
Region. The template does not create a trail because organizations commonly
manage trails at the account or organization level.

Alarm on Lambda errors and non-empty messages in the failure queue returned by
the stack.

## 5. Promote a definition

1. Create a numbered version of the development bot.
2. Point its `live` alias to that version.
3. Confirm that the Lambda commits one normalized export to `dev01`.
4. Open a pull request from `dev01` to `tst01` and review the JSON diff.
5. Approve and merge. The workflow waits for the `tst01` environment approval,
   assumes only the `tst01` role, deploys the bot, and runs a smoke test.
6. Repeat through `tst02`, `tst03`, and `prod`.

Rollback uses the same review path: revert the definition commit, open a pull
request to the next environment, and let the workflow create a new immutable
Lex version from the reverted content.

## Validation

Run these checks before requesting security or code review:

```bash
python3 -m unittest discover -s tests -v
python3 -m compileall -q lambda tests
cfn-lint cfn/*.yml
checkov -d cfn --framework cloudformation
actionlint .github/workflows/promote.yml
shellcheck scripts/teardown.sh
```

Also retain results from the security tools required by your organization. For
this project that normally includes secrets scanning, Python static analysis,
CloudFormation policy scanning, dependency and license review, IAM Access
Analyzer, and malware scanning of the final publication archive.

The repository has no packaged Python dependencies. `boto3` is supplied by the
Lambda runtime; the handler otherwise uses the Python standard library.

## Cleanup

The bucket stack retains buckets to prevent accidental artifact loss. The
cleanup script therefore empties versioned buckets only after explicit
confirmation:

```bash
scripts/teardown.sh \
  --region <aws-region> \
  --environments tst01,tst02,tst03,prod
```

Review the displayed account, Region, stacks, and bucket names before typing the
confirmation phrase. The script does not delete CloudTrail trails or the GitHub
token secret.

## Cost considerations

This sample can incur charges for Amazon S3 storage and requests, AWS Lambda,
Amazon CloudWatch Logs, AWS CloudTrail, AWS Secrets Manager, Amazon Lex runtime
requests, and data transfer. AWS CloudFormation and IAM do not have separate
usage charges. Delete test resources and retained artifacts when finished.

## Limitations

- This sample demonstrates configuration promotion, not conversation-data
  migration or a production chatbot architecture.
- The included bot is synthetic and English (`en_US`) only.
- The sample does not configure conversation logs or Lambda code hooks.
- GitHub remains an external trust boundary. Production implementations should
  evaluate a GitHub App, repository ownership, token rotation, organization
  controls, and incident response.
- Branch and GitHub-environment protection are required configuration outside
  this repository and must be verified separately.

## License

This project is licensed under the MIT-0 license. See [`LICENSE`](LICENSE).

## Contributors
- AWS ProServe
