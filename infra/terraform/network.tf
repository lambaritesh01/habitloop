# VPC with public, private application and private data subnets in two AZs (doc 07 section 1).

locals {
  public_cidrs = ["10.30.0.0/24", "10.30.1.0/24"]
  app_cidrs    = ["10.30.10.0/24", "10.30.11.0/24"]
  data_cidrs   = ["10.30.20.0/24", "10.30.21.0/24"]
  use_nat      = var.egress_mode == "nat_gateway"
}

resource "aws_vpc" "main" {
  cidr_block           = var.vpc_cidr
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags                 = { Name = "${var.name}-vpc" }
}

resource "aws_internet_gateway" "main" {
  vpc_id = aws_vpc.main.id
  tags   = { Name = "${var.name}-igw" }
}

resource "aws_subnet" "public" {
  count                   = 2
  vpc_id                  = aws_vpc.main.id
  availability_zone       = var.azs[count.index]
  cidr_block              = local.public_cidrs[count.index]
  map_public_ip_on_launch = false
  tags                    = { Name = "${var.name}-public-${count.index}", Tier = "public" }
}

resource "aws_subnet" "app" {
  count             = 2
  vpc_id            = aws_vpc.main.id
  availability_zone = var.azs[count.index]
  cidr_block        = local.app_cidrs[count.index]
  tags              = { Name = "${var.name}-app-${count.index}", Tier = "app" }
}

resource "aws_subnet" "data" {
  count             = 2
  vpc_id            = aws_vpc.main.id
  availability_zone = var.azs[count.index]
  cidr_block        = local.data_cidrs[count.index]
  tags              = { Name = "${var.name}-data-${count.index}", Tier = "data" }
}

# ---- routing -------------------------------------------------------------------------------------------------------
resource "aws_route_table" "public" {
  vpc_id = aws_vpc.main.id
  tags   = { Name = "${var.name}-public" }
}

resource "aws_route" "public_internet" {
  route_table_id         = aws_route_table.public.id
  destination_cidr_block = "0.0.0.0/0"
  gateway_id             = aws_internet_gateway.main.id
}

resource "aws_route_table_association" "public" {
  count          = 2
  subnet_id      = aws_subnet.public[count.index].id
  route_table_id = aws_route_table.public.id
}

# One NAT gateway (AZ a) when egress_mode = nat_gateway. AZ b crosses AZ: a documented cost/availability trade-off.
resource "aws_eip" "nat" {
  count  = local.use_nat ? 1 : 0
  domain = "vpc"
  tags   = { Name = "${var.name}-nat" }
}

resource "aws_nat_gateway" "main" {
  count         = local.use_nat ? 1 : 0
  allocation_id = aws_eip.nat[0].id
  subnet_id     = aws_subnet.public[0].id
  tags          = { Name = "${var.name}-nat" }
  depends_on    = [aws_internet_gateway.main]
}

resource "aws_route_table" "app" {
  vpc_id = aws_vpc.main.id
  tags   = { Name = "${var.name}-app" }
}

resource "aws_route" "app_nat" {
  count                  = local.use_nat ? 1 : 0
  route_table_id         = aws_route_table.app.id
  destination_cidr_block = "0.0.0.0/0"
  nat_gateway_id         = aws_nat_gateway.main[0].id
}

resource "aws_route_table_association" "app" {
  count          = 2
  subnet_id      = aws_subnet.app[count.index].id
  route_table_id = aws_route_table.app.id
}

# The data tier has no route off the VPC at all.
resource "aws_route_table" "data" {
  vpc_id = aws_vpc.main.id
  tags   = { Name = "${var.name}-data" }
}

resource "aws_route_table_association" "data" {
  count          = 2
  subnet_id      = aws_subnet.data[count.index].id
  route_table_id = aws_route_table.data.id
}

# ---- free gateway endpoints (both egress modes) ----------------------------------------------------------------------
resource "aws_vpc_endpoint" "s3" {
  vpc_id            = aws_vpc.main.id
  service_name      = "com.amazonaws.${var.region}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = [aws_route_table.app.id]
  tags              = { Name = "${var.name}-s3" }
}

resource "aws_vpc_endpoint" "dynamodb" {
  vpc_id            = aws_vpc.main.id
  service_name      = "com.amazonaws.${var.region}.dynamodb"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = [aws_route_table.app.id]
  tags              = { Name = "${var.name}-dynamodb" }
}

# ---- interface endpoints (egress_mode = endpoints), one AZ to halve the hourly cost -----------------------------------
# RDS IAM authentication signs tokens locally, so no Secrets Manager endpoint is needed for the database; the JWT key
# secret still is (ECS pulls it with the execution role).
locals {
  interface_endpoints = var.egress_mode == "endpoints" ? toset(["ecr.api", "ecr.dkr", "logs", "secretsmanager", "events", "sqs"]) : toset([])
}

resource "aws_vpc_endpoint" "interface" {
  for_each            = local.interface_endpoints
  vpc_id              = aws_vpc.main.id
  service_name        = "com.amazonaws.${var.region}.${each.key}"
  vpc_endpoint_type   = "Interface"
  subnet_ids          = [aws_subnet.app[0].id]
  security_group_ids  = [aws_security_group.vpce.id]
  private_dns_enabled = true
  tags                = { Name = "${var.name}-${each.key}" }
}

# ---- network ACLs (stateless: ephemeral return ports are explicit; doc 07 section 8) ---------------------------------
locals {
  nacl_rules = {
    public = {
      ingress = [
        { n = 100, proto = "tcp", from = 443, to = 443, cidr = "0.0.0.0/0" },
        { n = 110, proto = "tcp", from = 80, to = 80, cidr = "0.0.0.0/0" },
        { n = 120, proto = "tcp", from = 1024, to = 65535, cidr = "0.0.0.0/0" },
      ]
      egress = [
        { n = 100, proto = "tcp", from = 8001, to = 8006, cidr = var.vpc_cidr },
        { n = 110, proto = "tcp", from = 443, to = 443, cidr = "0.0.0.0/0" },
        { n = 120, proto = "tcp", from = 1024, to = 65535, cidr = "0.0.0.0/0" },
      ]
    }
    app = {
      ingress = [
        { n = 100, proto = "tcp", from = 8001, to = 8006, cidr = var.vpc_cidr },
        { n = 110, proto = "tcp", from = 1024, to = 65535, cidr = "0.0.0.0/0" },
      ]
      egress = [
        { n = 100, proto = "tcp", from = 443, to = 443, cidr = "0.0.0.0/0" },
        { n = 110, proto = "tcp", from = 5432, to = 5432, cidr = var.vpc_cidr },
        { n = 120, proto = "tcp", from = 1024, to = 65535, cidr = var.vpc_cidr },
        { n = 130, proto = "tcp", from = 8001, to = 8006, cidr = var.vpc_cidr },
      ]
    }
    data = {
      ingress = [
        { n = 100, proto = "tcp", from = 5432, to = 5432, cidr = var.vpc_cidr },
      ]
      egress = [
        { n = 100, proto = "tcp", from = 1024, to = 65535, cidr = var.vpc_cidr },
      ]
    }
  }

  nacl_subnets = {
    public = aws_subnet.public[*].id
    app    = aws_subnet.app[*].id
    data   = aws_subnet.data[*].id
  }

  nacl_flat = flatten([
    for tier, dirs in local.nacl_rules : [
      for dir, rules in dirs : [
        for r in rules : merge(r, { tier = tier, dir = dir, key = "${tier}-${dir}-${r.n}" })
      ]
    ]
  ])
}

resource "aws_network_acl" "tier" {
  for_each   = local.nacl_subnets
  vpc_id     = aws_vpc.main.id
  subnet_ids = each.value
  tags       = { Name = "${var.name}-${each.key}" }
}

resource "aws_network_acl_rule" "tier" {
  for_each       = { for r in local.nacl_flat : r.key => r }
  network_acl_id = aws_network_acl.tier[each.value.tier].id
  rule_number    = each.value.n
  egress         = each.value.dir == "egress"
  protocol       = each.value.proto
  rule_action    = "allow"
  cidr_block     = each.value.cidr
  from_port      = each.value.from
  to_port        = each.value.to
}
