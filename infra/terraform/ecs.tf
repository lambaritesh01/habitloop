# ECS on Fargate in the private application subnets: six API services plus the pipeline loops (doc 07 section 4).
# Fargate availability on the Free plan is UNVERIFIED (gate G0); the documented fallback is ECS on EC2 with the same
# task definitions. Service-to-service calls use Service Connect names (plain HTTP inside the private subnets).

resource "aws_ecs_cluster" "main" {
  name = var.name

  setting {
    name  = "containerInsights"
    value = "disabled" # avoids per-metric cost; the free AWS/ECS metrics and the service logs are used
  }
}

resource "aws_service_discovery_http_namespace" "main" {
  name = "${var.name}.local"
}

# Loops of the event pipeline and the occurrence scheduler: the same modules that run locally (scripts/dev/events.ps1).
locals {
  pipeline_tag = coalesce(var.pipeline_image_tag, var.image_tag)
  db_host      = aws_db_instance.main.address
  db_url = { for r in ["user", "activity", "challenge", "integration", "recommendation", "relay", "scheduler", "challenge_worker", "integration_worker"] :
  r => "postgresql+psycopg://svc_${r}@${aws_db_instance.main.address}:5432/habitloop" }

  loops = {
    "integration-relay" = {
      module = "hl_integration.relay"
      env = {
        HL_RELAY_DB_URL              = local.db_url["relay"]
        HL_INTEGRATION_WORKER_DB_URL = local.db_url["integration_worker"]
        HL_EVENT_BUS_NAME            = aws_cloudwatch_event_bus.main.name
        HL_ALLOW_AWS_PUBLISH         = "1"
      }
    }
    "relay" = {
      module = "hl_activity.relay"
      env = {
        HL_RELAY_DB_URL        = local.db_url["relay"]
        HL_EVENT_BUS_NAME      = aws_cloudwatch_event_bus.main.name
        HL_ALLOW_AWS_PUBLISH   = "1"
        HL_ANALYTICS_QUEUE_URL = aws_sqs_queue.analytics.url
      }
    }
    "worker" = {
      module = "hl_challenge.worker"
      env    = { HL_WORKER_DB_URL = local.db_url["challenge_worker"] }
    }
    "challenge-relay" = {
      module = "hl_challenge.relay"
      env = {
        HL_RELAY_DB_URL          = local.db_url["relay"]
        HL_EVENT_BUS_NAME        = aws_cloudwatch_event_bus.main.name
        HL_ALLOW_AWS_PUBLISH     = "1"
        HL_ANALYTICS_QUEUE_URL   = aws_sqs_queue.analytics.url
        HL_CHALLENGE_EVENTS_FILE = "/tmp/challenge-events.jsonl"
      }
    }
    "analytics-consumer" = {
      module = "hl_analytics.consumer"
      env = {
        HL_DYNAMODB_TABLE      = aws_dynamodb_table.analytics.name
        HL_ANALYTICS_QUEUE_URL = aws_sqs_queue.analytics.url
        HL_ANALYTICS_DLQ_URL   = aws_sqs_queue.analytics_dlq.url
      }
    }
    "scheduler" = {
      module = "hl_activity.maintenance"
      env    = { HL_SCHEDULER_DB_URL = local.db_url["scheduler"] }
    }
  }

  alb_base = "https://${aws_lb.main.dns_name}"

  common_env = {
    HL_ENV = "aws"
    # explicit cloud opt-in (habitloop_common.guard); never set locally
    HL_ALLOW_AWS_RUNTIME = "1"
    HL_LOG_LEVEL         = "INFO"
    AWS_REGION           = var.region
    HL_DB_IAM_AUTH       = "1"
  }

  api_env = {
    user = { HL_DB_URL = local.db_url["user"] }
    activity = {
      HL_DB_URL = local.db_url["activity"]
    }
    challenge = {
      HL_DB_URL       = local.db_url["challenge"]
      HL_ACTIVITY_URL = "http://activity:8002"
      HL_USER_URL     = "http://user:8001"
    }
    integration = {
      HL_DB_URL       = local.db_url["integration"]
      HL_ACTIVITY_URL = "http://activity:8002"
    }
    analytics = {
      HL_DYNAMODB_TABLE = aws_dynamodb_table.analytics.name
    }
    recommendation = {
      HL_DB_URL        = local.db_url["recommendation"]
      HL_ACTIVITY_URL  = "http://activity:8002"
      HL_ANALYTICS_URL = "http://analytics:8005"
    }
  }

  workloads = merge(
    { for k, v in local.services : k => { kind = "api", repo = k, port = v.port } },
    { for k, v in local.loops : k => { kind = "loop", repo = "pipeline", port = 0 } }
  )

  # Final environment per workload. The User service signs tokens (private key from Secrets Manager); every other API
  # service only verifies with the public key. Maps are used so that the conditionals have one consistent type.
  workload_env = merge(
    { for k in keys(local.services) : k => merge(
      local.common_env,
      local.api_env[k],
      k == "user" ? tomap({}) : tomap({ HL_JWT_PUBLIC_KEY_PEM = tls_private_key.jwt.public_key_pem })
    ) },
    { for k, v in local.loops : k => merge(local.common_env, v.env) }
  )

  # Container fields that differ between API services (port, health check) and loops (command).
  container_extra = merge(
    { for k, v in local.services : k => {
      portMappings = [{ name = k, containerPort = v.port, protocol = "tcp" }]
      healthCheck = {
        command  = ["CMD-SHELL", "python -c \"import urllib.request as u; u.urlopen('http://127.0.0.1:${v.port}/api/${k}/health/live', timeout=3)\""]
        interval = 15
        timeout  = 5
        retries  = 3
      }
    } },
    { for k, v in local.loops : k => {
      command = ["python", "-m", v.module, "--loop", k == "scheduler" ? "30" : "2"]
    } }
  )
}

resource "aws_cloudwatch_log_group" "workload" {
  for_each          = local.workloads
  name              = "/habitloop/${each.key}"
  retention_in_days = var.log_retention_days
}

resource "aws_ecs_task_definition" "workload" {
  for_each                 = local.workloads
  family                   = "${var.name}-${each.key}"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = var.task_cpu
  memory                   = var.task_memory
  execution_role_arn       = aws_iam_role.exec[each.key].arn
  task_role_arn            = aws_iam_role.task[each.key].arn

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "X86_64"
  }

  container_definitions = jsonencode([merge(
    {
      name                   = each.key
      image                  = "${aws_ecr_repository.repo[each.value.repo].repository_url}:${each.value.repo == "pipeline" ? local.pipeline_tag : var.image_tag}"
      essential              = true
      readonlyRootFilesystem = each.value.kind == "api" # loops write a scratch file under /tmp
      linuxParameters        = { initProcessEnabled = true }
      environment            = [for k, v in local.workload_env[each.key] : { name = k, value = v }]
      secrets = concat(
        each.key == "user" ? [{ name = "HL_JWT_PRIVATE_KEY_PEM", valueFrom = aws_secretsmanager_secret.jwt_private.arn }] : [],
        each.key == "integration" ? [{ name = "HL_PARTNER_MASTER_KEY", valueFrom = aws_secretsmanager_secret.partner_master.arn }] : []
      )
      logConfiguration = {
        logDriver = "awslogs"
        options = {
          awslogs-group         = aws_cloudwatch_log_group.workload[each.key].name
          awslogs-region        = var.region
          awslogs-stream-prefix = each.key
        }
      }
    },
    local.container_extra[each.key]
  )])
}

resource "aws_ecs_service" "workload" {
  for_each        = var.deploy_workloads ? local.workloads : {}
  name            = each.key
  cluster         = aws_ecs_cluster.main.id
  task_definition = aws_ecs_task_definition.workload[each.key].arn
  launch_type     = "FARGATE"
  desired_count   = each.value.kind == "api" ? local.services[each.key].min : 1

  deployment_minimum_healthy_percent = each.value.kind == "api" ? 100 : 0
  deployment_maximum_percent         = 200
  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }

  network_configuration {
    subnets          = aws_subnet.app[*].id
    security_groups  = [aws_security_group.ecs.id]
    assign_public_ip = false
  }

  dynamic "load_balancer" {
    for_each = each.value.kind == "api" ? [1] : []
    content {
      target_group_arn = aws_lb_target_group.svc[each.key].arn
      container_name   = each.key
      container_port   = each.value.port
    }
  }

  dynamic "service_connect_configuration" {
    for_each = each.value.kind == "api" ? [1] : []
    content {
      enabled   = true
      namespace = aws_service_discovery_http_namespace.main.arn
      service {
        port_name = each.key
        client_alias {
          port     = each.value.port
          dns_name = each.key
        }
      }
    }
  }

  lifecycle { ignore_changes = [desired_count] } # owned by autoscaling for the API services

  depends_on = [aws_lb_listener_rule.svc, aws_vpc_endpoint.interface, aws_nat_gateway.main]
}

# ---- autoscaling (the demo drives load with a script; doc 07 section 4) -----------------------------------------------
resource "aws_appautoscaling_target" "svc" {
  for_each           = var.deploy_workloads ? local.services : {}
  service_namespace  = "ecs"
  scalable_dimension = "ecs:service:DesiredCount"
  resource_id        = "service/${aws_ecs_cluster.main.name}/${aws_ecs_service.workload[each.key].name}"
  min_capacity       = each.value.min
  max_capacity       = each.value.max
}

resource "aws_appautoscaling_policy" "cpu" {
  for_each           = var.deploy_workloads ? local.services : {}
  name               = "${var.name}-${each.key}-cpu"
  policy_type        = "TargetTrackingScaling"
  service_namespace  = aws_appautoscaling_target.svc[each.key].service_namespace
  scalable_dimension = aws_appautoscaling_target.svc[each.key].scalable_dimension
  resource_id        = aws_appautoscaling_target.svc[each.key].resource_id

  target_tracking_scaling_policy_configuration {
    target_value       = 60
    scale_out_cooldown = 60
    scale_in_cooldown  = 300
    predefined_metric_specification { predefined_metric_type = "ECSServiceAverageCPUUtilization" }
  }
}

resource "aws_appautoscaling_policy" "requests" {
  for_each           = { for k, v in local.services : k => v if var.deploy_workloads && k != "analytics" && k != "recommendation" }
  name               = "${var.name}-${each.key}-requests"
  policy_type        = "TargetTrackingScaling"
  service_namespace  = aws_appautoscaling_target.svc[each.key].service_namespace
  scalable_dimension = aws_appautoscaling_target.svc[each.key].scalable_dimension
  resource_id        = aws_appautoscaling_target.svc[each.key].resource_id

  target_tracking_scaling_policy_configuration {
    target_value       = 200
    scale_out_cooldown = 60
    scale_in_cooldown  = 300
    predefined_metric_specification {
      predefined_metric_type = "ALBRequestCountPerTarget"
      resource_label         = "${aws_lb.main.arn_suffix}/${aws_lb_target_group.svc[each.key].arn_suffix}"
    }
  }
}
