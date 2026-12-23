# Threat model

## Scope

This document covers the sample pipeline that captures one Amazon Lex V2 bot
from a development account and promotes its reviewed JSON definition through
protected GitHub environments into target AWS accounts.

This sample does not process customer conversations, production data, or
regulated data. The included appointment bot uses synthetic configuration and
utterances. A production implementation requires a workload-specific threat
model and security review.

## Assets

- Fine-grained GitHub token used by the capture Lambda
- GitHub branch history and pull-request approvals
- GitHub Actions OIDC tokens and target-account IAM roles
- Raw Lex export archives and deployment import archives in Amazon S3
- Lex bot definitions, versions, and aliases
- CloudTrail, EventBridge, Lambda, GitHub Actions, and CloudFormation audit data

## Trust boundaries

1. A developer changes the configured Lex alias in the development account.
2. CloudTrail and EventBridge deliver the alias event to the capture Lambda.
3. The Lambda downloads a service-generated archive and writes to Amazon S3.
4. The Lambda uses a fine-grained token to commit normalized JSON to GitHub.
5. A reviewer approves promotion between protected environment branches.
6. GitHub exchanges an OIDC token for temporary AWS credentials.
7. The workflow uploads an import archive and updates one environment stack.

There are no inbound network listeners in this sample. Outbound HTTPS is used
to download the Lex export and call the GitHub API.

## Threats and controls

| Threat | Control in this sample | Residual consideration |
|---|---|---|
| A different bot or alias triggers capture | EventBridge and Lambda both validate the exact bot ID and alias | Protect changes to the capture stack |
| A malformed archive writes outside `bot-definition/` | Archive paths, links, duplicate names, size, and file count are validated | Reassess limits for unusually large bots |
| A deleted intent remains in Git | Each commit explicitly deletes stale files in the bot-definition subtree | Review generated deletion diffs |
| GitHub write fails after export | The Lambda raises an error; retries and a dead-letter queue retain failure evidence | Alarm on queue depth and Lambda errors |
| Concurrent releases race | Lambda reserved concurrency is one; Git ref updates are non-forced | Event delivery order is not guaranteed; reviewers must verify version metadata |
| Token is disclosed | Token is stored in Secrets Manager and never logged | Set expiry, rotate it, and prefer a GitHub App for long-lived production use |
| Untrusted workflow assumes an AWS role | Each role requires an exact repository/environment OIDC subject and audience | Protect GitHub environments and workflow files |
| Third-party action changes after review | Actions are pinned to full commit SHAs | Review Dependabot updates before merging |
| Workflow modifies unrelated AWS resources | The GitHub role is scoped to one import prefix and one stack name, has no Lex or IAM write permissions, and must name the CloudFormation execution role for every stack change; the execution role is scoped to tagged Lex resources and one runtime-role name | Lex create/import APIs still require `Resource: "*"` with request-tag conditions on the execution role; review this residual risk |
| Workflow retags another bot or alias in the account, such as an Amazon Connect bot, to gain control of it | Permissions constrained only by request tags, including `lex:TagResource`, exist only on the execution role, which only CloudFormation can assume; the workflow can reach Lex only through its own `lexbot-<env>` stack, and the execution role cannot describe or update a bot that lacks this environment's tags | A workflow that deploys a modified template to its own stack acts with the execution role, so protect `cfn/` and workflow files and keep unrelated Lex bots in separate accounts where possible |
| Runtime role's permissions boundary is removed | With `RuntimeRolePermissionsBoundaryArn` set, the execution role can create the runtime role only with that boundary and has no `iam:DeleteRolePermissionsBoundary` | Without the parameter, no boundary is enforced |
| Import archive is overwritten | S3 versioning is required and the exact object version is passed to CloudFormation | Configure retention to match organizational requirements |
| Artifact bucket becomes public | All four S3 Block Public Access settings, bucket-owner enforcement, and TLS-only policies | Monitor account-level and bucket-level controls |
| Sensitive examples are committed | Sample content is synthetic; reviewers inspect plain JSON diffs | Do not place real utterances, PII, PHI, credentials, or customer data in bot definitions |
| Branch protection is bypassed | Protected GitHub environments and branch rules are required | Repository administrators retain platform-level authority |

## Security-sensitive assumptions

- The development account contains only synthetic bot configuration suitable
  for source control.
- The fine-grained GitHub token can write only the intended repository contents
  and has an expiry date.
- Every target account has a separate deployment role and protected GitHub
  environment.
- CloudTrail records write management events in the development Region.
- S3 buckets remain private and versioned.
- Changes to IAM, workflow files, branch rules, token scope, data classification,
  or the bot's use of code hooks require another security review.

## Verification evidence to retain

- Exact source commit reviewed
- Pull-request approval and branch/environment protection configuration
- IAM Access Analyzer results for every policy
- Secrets, Python, CloudFormation, dependency, and malware scan reports
- A failed OIDC assumption from an unauthorized branch/environment
- Successful deployment, smoke test, rollback, and cleanup in non-production accounts
- Dead-letter and retry test for a deliberately failed GitHub API call
