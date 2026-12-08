# Security

## Reporting a vulnerability

Do not report a suspected vulnerability through a public GitHub issue.

Report it through the [AWS vulnerability reporting process](https://aws.amazon.com/security/vulnerability-reporting/). Include the repository name, affected files, reproduction steps, and potential impact.

## Sample-code scope

This repository contains non-production sample code. It is not a security or
compliance solution. Before adapting it for production, perform a workload-
specific threat model, security review, operational review, and testing that
meet your organization's requirements.

Do not use customer data, personally identifiable information, protected health
information, credentials, or production conversation data with this sample.

## AWS services used

Amazon Lex V2, AWS CloudTrail, Amazon EventBridge, AWS Lambda, Amazon Simple
Queue Service (Amazon SQS), Amazon Simple Storage Service (Amazon S3), AWS
Secrets Manager, AWS Identity and Access Management (IAM), AWS CloudFormation,
and Amazon CloudWatch Logs.

## Prerequisites for a secure deployment

- Deploy only to non-production AWS accounts. Use a separate account per
  environment, each with its own GitHub OIDC deployment role.
- Enable AWS CloudTrail write-management events in the development account and
  Region. The capture path does not run without them.
- Protect every promotion branch and matching GitHub environment: require
  independent pull-request and deployment approvals, restrict deployments to
  the matching branch, and deny force pushes and deletion.
- Use a fine-grained GitHub token limited to one repository with Contents
  read and write, set an expiration date, and name a rotation owner. Prefer a
  GitHub App installation token for long-lived use.

## Known security considerations

The items below are accepted for this sample and are not suitable for
production as written.

| Item | Severity | Why it exists | Production recommendation |
|------|----------|---------------|---------------------------|
| The capture Lambda function is not in a VPC | Medium | The function needs HTTPS egress to the GitHub API. A VPC would require a NAT gateway, which adds cost to a sample. | Place the function in private subnets with a NAT gateway or an egress proxy limited to `api.github.com` and the Lex export host. Enable VPC Flow Logs. Use VPC endpoints for Amazon S3 and AWS Secrets Manager. |
| `cloudformation:GetTemplateSummary` is granted on `Resource: "*"` in the deployment role | Low | AWS lists the stack resource type as optional for this action, and the first deployment has no stack ARN. The action is read-only. | For update-only deployments, scope it to `arn:aws:cloudformation:<region>:<account>:stack/lexbot-<env>/*` in a separate statement. |
| Capture-stack resources (queue, role, function, log group) carry no `Project` tag | Low | The capture template does not tag its resources. | Deploy the capture stack with `--tags Project=lex-gitops-promotion`, and add organization-required tags. |

## Production hardening recommendations

- Run the threat model in `docs/THREAT_MODEL.md` again for your workload before
  changing any permission, adding code hooks, conversation logs, or other
  integrations.
- Replace the GitHub token with a GitHub App and short-lived installation
  tokens, and restrict writes to the capture branch to that identity.
- Attach a permissions boundary to the roles (the templates accept one) and
  review the final policies with IAM Access Analyzer.
- Alarm on AWS Lambda errors and on a non-empty failure queue, and retain AWS
  CloudTrail, GitHub, and AWS CloudFormation records as promotion evidence.
- Define Amazon S3 lifecycle rules that match your evidence-retention period,
  and monitor changes to bucket policies.
- Use customer managed AWS KMS keys for the buckets, the queue, and the secret if
  your policy requires them.
- Review every Dependabot update to GitHub Actions before merging, and keep the
  Actions pinned to full commit SHAs.
- Pin the capture Lambda package to an immutable Amazon S3 object version and
  record its SHA-256 hash as review evidence.

## Cleanup

Run `scripts/teardown.sh` with credentials for a non-production account to
delete the stacks and buckets. The script shows the account, Region, stacks,
and buckets and requires a typed confirmation phrase. It does not delete AWS
CloudTrail trails, the shared GitHub OIDC provider, or the GitHub token secret.
Revoke the GitHub token separately.

## Dependencies

The capture Lambda function uses the Python standard library and the AWS SDK
for Python (Boto3) that the Lambda runtime provides. The workflow uses
`actions/checkout` and `aws-actions/configure-aws-credentials`, each pinned to
a full commit SHA. See `THIRD-PARTY-LICENSES`.
