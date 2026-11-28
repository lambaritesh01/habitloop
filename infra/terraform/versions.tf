# HabitLoop AWS infrastructure (Phase 7 preparation).
#
# STATUS: SOURCE ONLY. Terraform is not installed on the development machine, so this configuration has never been
# formatted, validated, planned or applied, and nothing in it has touched AWS. Every resource below is a proposal that
# follows docs 02/05/07/08/09 of the local architecture set; deployability on the AWS Free plan is UNPROVEN until the
# approval-gated cloud gate G0 (see README.md).

terraform {
  required_version = ">= 1.9"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 5.60, < 7.0"
    }
    tls = {
      source  = "hashicorp/tls"
      version = "~> 4.0"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }

  # Local state on purpose: the state holds the private-CA key and the generated partner key. Keep the directory
  # outside the repository (set via -state=...) and never commit it. A remote backend is a G0 decision.
}
