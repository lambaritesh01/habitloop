variable "allowed_account_ids" {
  description = "The ONLY AWS account Terraform may touch (the personal NAGP account). Supplied from an untracked tfvars file; no default on purpose."
  type        = list(string)
  validation {
    condition     = length(var.allowed_account_ids) == 1 && can(regex("^[0-9]{12}$", var.allowed_account_ids[0]))
    error_message = "Exactly one 12-digit account id is required."
  }
}

variable "region" {
  type    = string
  default = "us-east-1"
}

variable "name" {
  description = "Resource name prefix."
  type        = string
  default     = "habitloop"
}

variable "azs" {
  description = "Two availability zones."
  type        = list(string)
  default     = ["us-east-1a", "us-east-1b"]
}

variable "vpc_cidr" {
  type    = string
  default = "10.30.0.0/16"
}

variable "egress_mode" {
  description = "How private subnets reach AWS APIs: nat_gateway (one NAT, about USD 1.1/day) or endpoints (interface endpoints, about USD 1.4-1.7/day). Both keep the free S3 and DynamoDB gateway endpoints."
  type        = string
  default     = "nat_gateway"
  validation {
    condition     = contains(["nat_gateway", "endpoints"], var.egress_mode)
    error_message = "egress_mode must be nat_gateway or endpoints."
  }
}

variable "image_tag" {
  description = "Immutable image tag pushed to every ECR repository (for example a git SHA)."
  type        = string
}

variable "frontend_package_key" {
  description = "S3 key (in the artifact bucket) of the zip built by scripts/deploy/build_packages.py frontend."
  type        = string
  default     = "lambda/habitloop-frontend.zip"
}

variable "lambda_package_bucket_key" {
  description = "S3 key (in the artifact bucket) of the zip that holds the event-processor and occurrence-sweeper handlers."
  type        = string
  default     = "lambda/habitloop-lambdas.zip"
}

variable "db_engine_version" {
  type    = string
  default = "17"
}

variable "db_instance_class" {
  description = "A Free-plan-eligible class (db.t4g.micro / db.t3.micro); eligibility is verified at gate G0."
  type        = string
  default     = "db.t4g.micro"
}

variable "alert_email" {
  description = "Optional email for the SNS alarm subscription (must be confirmed by the recipient); empty = alarms only in the console."
  type        = string
  default     = ""
}

variable "log_retention_days" {
  type    = number
  default = 7
}

variable "task_cpu" {
  type    = number
  default = 256
}

variable "task_memory" {
  type    = number
  default = 512
}

variable "tags" {
  type    = map(string)
  default = {}
}
