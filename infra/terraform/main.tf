provider "aws" {
  region              = var.region
  allowed_account_ids = var.allowed_account_ids

  default_tags {
    tags = merge({
      Project   = "habitloop"
      ManagedBy = "terraform"
      Purpose   = "nagp-case-study"
    }, var.tags)
  }
}

data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

# The six backend services: one source of truth for ports, sizing, scaling and ALB routing.
# The ports and the /api/<service> prefixes equal habitloop_common.config.SERVICES (checked by a static test).
locals {
  services = {
    user           = { port = 8001, min = 1, max = 3, priority = 10 }
    activity       = { port = 8002, min = 1, max = 3, priority = 20 }
    challenge      = { port = 8003, min = 1, max = 3, priority = 30 }
    integration    = { port = 8004, min = 1, max = 3, priority = 40 }
    analytics      = { port = 8005, min = 1, max = 3, priority = 50 }
    recommendation = { port = 8006, min = 1, max = 2, priority = 60 }
  }

  # Services whose database role connects with an IAM token (no stored password).
  db_services = ["user", "activity", "challenge", "integration", "recommendation"]

  account_id = data.aws_caller_identity.current.account_id
  partition  = data.aws_partition.current.partition
}
