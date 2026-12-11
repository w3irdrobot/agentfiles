---
id: "002"
status: planned
depends_on: ["001"]
blockers: []
os: any
workload: heavy
---

# 002 — AWS network and Fedora node OpenTofu modules

## Outcome

Two reusable OpenTofu modules (`keel/tofu/modules/aws-network` and
`keel/tofu/modules/aws-node`) can provision a Fedora EC2 coding node with an
encrypted root and data volume, a non-sudo execution user with key-only SSH,
key-only `root` SSH for administration, and a security group that keeps port 22
closed unless a single bootstrap CIDR is explicitly supplied.

## Scope

Included:

- Add `.terraform/` to `.gitignore`.
- Create `keel/tofu/modules/aws-network/` (`versions.tf`, `variables.tf`,
  `main.tf`, `outputs.tf`):
  - OpenTofu `>= 1.8`, `hashicorp/aws` `~> 5.0`.
  - VPC with DNS support and DNS hostnames enabled, one public subnet with
    public IP assignment, internet gateway, route table and association, and an
    S3 gateway VPC endpoint attached to the route table.
  - Security group allowing all egress, intra-VPC ingress (`self = true`), and
    an inbound TCP/22 rule created **only** when `var.bootstrap_ssh_cidr != null`
    (default `null`, so zero public ingress by default).
  - Outputs: `vpc_id`, `subnet_id`, `security_group_id`, `s3_endpoint_id`.
- Create `keel/tofu/modules/aws-node/` (`versions.tf`, `variables.tf`,
  `main.tf`, `outputs.tf`, `templates/cloud-init.yaml.tftpl`):
  - OpenTofu `>= 1.8`, `hashicorp/aws` `~> 5.0`.
  - Fedora Cloud AMI lookup (`data.aws_ami.fedora`, skipped when `var.ami_id`
    is provided) owned by official Fedora AWS account `125523088429`, filtering
    for `Fedora-Cloud-Base-AmazonEC2.*` matching `var.architecture` (`x86_64`
    or `arm64`, default `x86_64`).
  - EC2 instance (`aws_instance.node`) with IMDSv2 required
    (`http_tokens = "required"`), EBS-encrypted `gp3` root volume (`var.root_gb`,
    default `40`), and a separate EBS-encrypted `gp3` data volume
    (`aws_ebs_volume.data` + `aws_volume_attachment.data`, `var.data_gb`,
    default `200`, `device_name = "/dev/sdf"`).
  - Optional IAM role, inline S3 policy for `var.kache_bucket_arn` (bucket +
    objects), and instance profile created only when `var.kache_bucket_arn != null`
    (default `null`).
  - Minimal `cloud-init.yaml.tftpl` containing no secrets:
    - Disables SSH password auth (`ssh_pwauth: false`) and allows key-only
      `root` login (`disable_root: false`) with `var.ssh_public_keys`.
    - Creates the dedicated execution user (`var.exec_user`, default
      `w3irdrobot`) with `sudo: false`, `lock_passwd: true`, `shell: /bin/bash`,
      and `var.ssh_public_keys`.
    - Ensures `/root/.ssh` and `/home/<exec_user>/.ssh` are mode `0700` and
      their `authorized_keys` files are mode `0600`.
  - Outputs: `instance_id`, `public_ip`, `private_ip`, `admin_user` (`"root"`),
    `exec_user`, `data_device_name`, `data_volume_id`.
- Add offline unit tests in `tests/test_keel_aws_tofu.py` checking the module
  contracts (default closed SSH, no `0.0.0.0/0` ingress, EBS encryption on both
  volumes, IMDSv2 required, optional Kache IAM profile, and cloud-init non-sudo
  execution user / key-only SSH / file modes).

Out of scope:

- Example fleet root and README (`003`).
- State encryption, Bitwarden, Ansible roles, Btrfs formatting, Tailscale, and
  Proxmox.
- Live AWS `plan`/`apply` (workers have no AWS credentials; the user runs the
  live trial after this feature merges).

## Dependencies and decisions

- Depends on `001` (provides pinned `opentofu` in `flake.nix` for formatting
  and validation).
- [Keel design](../design.md) (*Boundaries and trust*, *Creating an AWS node*)
- [D-007](../decisions.md#d-007--no-luks-in-the-guest)
- [D-009](../decisions.md#d-009--bootstrap-over-ssh-then-close-the-port)
- [D-010](../decisions.md#d-010--fedora-first-macos-adopt-only-next)
- [D-020](../decisions.md#d-020--trust-operator-and-fleet-inputs-enforce-a-plain-non-sudo-execution-user)

## Implementation plan

1. Add `.terraform/` to `.gitignore`.
2. Create `keel/tofu/modules/aws-network/` (`versions.tf`, `variables.tf`,
   `main.tf`, `outputs.tf`) following the `opentofu-conventions` skill.
3. Create `keel/tofu/modules/aws-node/` (`versions.tf`, `variables.tf`,
   `main.tf`, `outputs.tf`, `templates/cloud-init.yaml.tftpl`).
4. Add `tests/test_keel_aws_tofu.py` (proposed) to verify the static module and
   cloud-init invariants offline without Nix or network access.
5. Format and validate both modules with the pinned `tofu` from `keel-tools`
   (running `tofu init -backend=false && tofu validate` in temporary copies so
   no `.terraform` state is left behind).

## Acceptance criteria

- [ ] `tofu fmt -check -recursive keel/tofu` passes cleanly.
- [ ] `tofu init -backend=false && tofu validate` passes in temporary copies of
      both `keel/tofu/modules/aws-network` and `keel/tofu/modules/aws-node`
      using the pinned `tofu` from `.#keel-tools`.
- [ ] `aws-network` defaults `bootstrap_ssh_cidr` to `null` and creates no
      public ingress rule when it is `null`; no `0.0.0.0/0` SSH rule exists.
- [ ] `aws-node` enables EBS encryption on both root and data `gp3` volumes,
      enforces IMDSv2 (`http_tokens = "required"`), makes the Kache IAM
      instance profile optional (`kache_bucket_arn = null`), and configures a
      non-sudo execution user with locked password, key-only SSH, and locked
      down `.ssh` permissions (`0700`/`0600`).
- [ ] `python3 -m unittest discover -s tests -v` passes offline.

## Validation plan

- `tofu fmt -check -recursive keel/tofu` (using `tofu` from `nix build .#keel-tools`)
- Run `tofu init -backend=false && tofu validate` on temporary copies of
  `keel/tofu/modules/aws-network` and `keel/tofu/modules/aws-node`.
- `python3 -m unittest discover -s tests -v`

## Results

Not started.
