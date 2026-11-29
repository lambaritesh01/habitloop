"""Generates docs/diagrams/habitloop-aws-network.svg (the editable source of the rendered diagram).

Standard library only. Run:  python docs/diagrams/make_network_diagram.py
Render a PNG with any browser, e.g.  msedge --headless --screenshot=out.png --window-size=1700,1180 file:///.../habitloop-aws-network.svg

Colours: solid = deployed; dashed grey = intended but NOT deployed (CloudFront and S3 static hosting).
No account id, resource id or ARN appears in the diagram.
"""

from __future__ import annotations

import pathlib
from xml.sax.saxutils import escape

W, H = 1700, 1250
out: list[str] = []


def add(s: str) -> None:
    out.append(s)


def box(x, y, w, h, title, sub="", fill="#ffffff", stroke="#232f3e", dash=False, tc="#111", size=13, rx=6, sw=1.6):
    d = ' stroke-dasharray="7 5"' if dash else ""
    add(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" fill="{fill}" stroke="{stroke}" stroke-width="{sw}"{d}/>')
    ty = y + 8 + size
    add(f'<text x="{x + 8}" y="{ty}" font-size="{size}" font-weight="700" fill="{tc}">{escape(title)}</text>')
    for i, line in enumerate(sub.split("\n") if sub else []):
        add(f'<text x="{x + 8}" y="{ty + 16 * (i + 1)}" font-size="11.5" fill="#333">{escape(line)}</text>')


def arrow(x1, y1, x2, y2, label="", color="#1f4e9c", dash=False, lx=None, ly=None, anchor="middle"):
    d = ' stroke-dasharray="6 5"' if dash else ""
    add(f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{color}" stroke-width="2"{d} marker-end="url(#a-{color[1:]})"/>')
    if label:
        mx = lx if lx is not None else (x1 + x2) / 2
        my = ly if ly is not None else (y1 + y2) / 2 - 5
        add(f'<text x="{mx}" y="{my}" font-size="11" fill="{color}" text-anchor="{anchor}" paint-order="stroke" stroke="#fff" stroke-width="4">{escape(label)}</text>')


add(f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" font-family="Segoe UI, Arial, sans-serif">')
add("<defs>")
for c in ("1f4e9c", "b45309", "6b7280", "0f766e", "9d174d"):
    add(f'<marker id="a-{c}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" orient="auto-start-reverse"><path d="M0 0L10 5L0 10z" fill="#{c}"/></marker>')
add("</defs>")
add(f'<rect width="{W}" height="{H}" fill="#fafafa"/>')
add('<text x="20" y="30" font-size="22" font-weight="700" fill="#111">HabitLoop - deployed AWS network architecture (us-east-1, frontend_mode = "direct")</text>')
add('<text x="20" y="50" font-size="12.5" fill="#444">Temporary personal-account deployment. Solid = deployed and verified; dashed grey = intended but NOT deployed (CloudFront and S3 static hosting; blocked by AWS account verification).</text>')

# ---- legend
box(1290, 62, 390, 108, "Legend", "", fill="#fff", stroke="#999", size=12)
add('<rect x="1302" y="94" width="26" height="14" fill="#e8f1ff" stroke="#232f3e"/><text x="1336" y="106" font-size="11.5">Deployed component</text>')
add('<rect x="1302" y="114" width="26" height="14" fill="#f3f4f6" stroke="#6b7280" stroke-dasharray="5 3"/><text x="1336" y="126" font-size="11.5">Intended, NOT deployed / unused</text>')
add('<line x1="1302" y1="142" x2="1328" y2="142" stroke="#1f4e9c" stroke-width="2"/><text x="1336" y="146" font-size="11.5">HTTPS / TLS</text>')
add('<line x1="1302" y1="158" x2="1328" y2="158" stroke="#0f766e" stroke-width="2"/><text x="1336" y="162" font-size="11.5">Private traffic inside the VPC</text>')
add('<line x1="1520" y1="142" x2="1546" y2="142" stroke="#b45309" stroke-width="2"/><text x="1554" y="146" font-size="11.5">Events / messages</text>')
add('<line x1="1520" y1="158" x2="1546" y2="158" stroke="#9d174d" stroke-width="2"/><text x="1554" y="162" font-size="11.5">Monitoring / alerts</text>')

# ---- clients and edge
box(20, 380, 150, 70, "Browser / user", "HTTPS", fill="#fff", stroke="#555")
box(20, 480, 150, 70, "Partner simulator", "signed events (HMAC)", fill="#fff", stroke="#555")
box(210, 80, 360, 90, "Lambda Web Function (nodejs24.x, arm64)", "SvelteKit server; AWS-managed regional HTTPS\nendpoint, ApplicationManaged auth (app sessions,\nCSRF); rate ceiling 100 rps. NOT a CDN, no WAF", fill="#e8f1ff")
box(210, 190, 175, 60, "CloudFront (NOT deployed)", "blocked: account verification", fill="#f3f4f6", stroke="#6b7280", dash=True, tc="#555", size=12)
box(395, 190, 175, 60, "S3 frontend bucket", "exists, EMPTY, private;\nnot in the request path", fill="#f3f4f6", stroke="#6b7280", dash=True, tc="#555", size=12)

# ---- VPC
add('<rect x="205" y="270" width="1040" height="880" rx="10" fill="#f6fbf6" stroke="#2e7d32" stroke-width="2.5"/>')
add('<text x="215" y="292" font-size="14" font-weight="700" fill="#1b5e20">VPC 10.30.0.0/16 - two Availability Zones (a, b)</text>')
add('<line x1="725" y1="300" x2="725" y2="1140" stroke="#9ca3af" stroke-dasharray="4 6"/>')
add('<text x="450" y="312" font-size="12" fill="#555" text-anchor="middle">Availability Zone a</text><text x="985" y="312" font-size="12" fill="#555" text-anchor="middle">Availability Zone b</text>')

# tiers
tiers = [
    (322, 150, "Public subnets (NACL: 80/443 in, 443 + 8001-8006 out)", "#fff7e6", "#b45309"),
    (490, 340, "Private application subnets (route: NAT gateway)", "#eef6ff", "#1f4e9c"),
    (845, 175, "Private data subnets (NO route off the VPC)", "#fdeef0", "#9d174d"),
]
for y, h, label, fill, stroke in tiers:
    add(f'<rect x="215" y="{y}" width="1020" height="{h}" rx="8" fill="{fill}" stroke="{stroke}" stroke-width="1.4"/>')
    add(f'<text x="{760 if y == 845 else 225}" y="{y + 16}" font-size="12" font-weight="700" fill="{stroke}">{escape(label)}</text>')

box(235, 345, 120, 60, "Internet Gateway", "VPC edge", fill="#e8f1ff", size=12)
box(380, 345, 620, 100, "Public Application Load Balancer (both AZs)", "HTTPS 443 (TLS 1.3 policy, project-CA cert in ACM) + HTTP 80 redirect\nTLS terminates here. Path routing /api/<service>/ to six target groups", fill="#e8f1ff")
box(1030, 345, 190, 100, "NAT gateway (AZ a)", "egress for ECR pulls and\nAWS APIs from private subnets", fill="#e8f1ff", size=12)

box(235, 515, 480, 150, "ECS Fargate: six API services (1 task each, CPU autoscaling)", "user 8001 | activity 8002 | challenge 8003\nintegration 8004 | analytics 8005 | recommendation 8006\nALB to tasks: plain HTTP, security-group restricted", fill="#e8f1ff", size=12.5)
box(735, 515, 480, 150, "ECS Fargate: six background workloads", "relay | integration-relay | worker\nchallenge-relay | analytics-consumer | scheduler\nOutbox relays, event consumers, occurrence scheduler", fill="#e8f1ff", size=12.5)
box(345, 690, 300, 105, "Lambda: partner event processor", "python3.14, VPC-attached; EventBridge target;\nnormalises events into PostgreSQL; on-failure DLQ", fill="#e8f1ff", size=12.5)
box(660, 690, 260, 105, "Gateway VPC endpoints", "S3 and DynamoDB (free), used from\nthe application subnets", fill="#e8f1ff", size=12.5)
box(935, 690, 280, 105, "One-shot tasks (not running)", "db-init (roles, migrations)\nseed (demo history)", fill="#f3f4f6", stroke="#6b7280", dash=True, tc="#555", size=12.5)

box(235, 870, 480, 120, "RDS PostgreSQL 17 (Single-AZ, db.t4g.micro)", "private, encrypted, IAM authentication (no app passwords),\nTLS enforced; SG: 5432 from ECS and Lambda only;\none schema + role per service, row-level security;\nused by the APIs, the workloads and the Lambda", fill="#e8f1ff", size=12.5)
box(735, 870, 480, 110, "DB subnet group (subnet in AZ b, no standby)", "Multi-AZ is OFF by design (cost); 1-day backup", fill="#f3f4f6", stroke="#6b7280", dash=True, tc="#555", size=12.5)

# ---- regional services (outside VPC)
add('<rect x="1265" y="200" width="420" height="950" rx="10" fill="#fffdf3" stroke="#b45309" stroke-width="2"/>')
add('<text x="1275" y="222" font-size="14" font-weight="700" fill="#92400e">AWS regional services (outside the VPC)</text>')
svc = [
    (240, "ECR (7 private repositories)", "service images + pipeline image;\nbuilt by a temporary EC2 builder (removed)"),
    (305, "DynamoDB (analytics projection)", "on-demand; idempotent projection;\nreached via gateway endpoint"),
    (370, "EventBridge bus + rule", "rule integration.event.received -> Lambda\n(partner event processor); 1 h / 3 attempts + DLQ"),
    (435, "SQS: analytics queue + 2 DLQs", "analytics queue (redrive after 5 receives),\nanalytics DLQ, processor DLQ"),
    (500, "Secrets Manager (3 secrets)", "JWT private key, partner master key,\nRDS-managed master secret (names only)"),
    (565, "IAM (per-workload roles)", "task + execution roles; rds-db:connect per\nrole; no wildcard actions except unscopable"),
    (630, "S3 artifacts bucket (private, versioned)", "Lambda package; source zip for builds"),
]
for y, t, s in svc:
    box(1280, y, 390, 55, t, s, fill="#e8f1ff", size=12)
box(1280, 700, 390, 130, "CloudWatch", "JSON logs per service (7 days), dashboard,\nalarms: 5xx, p95 latency, unhealthy hosts, DLQs,\nqueue age, auth failures, task failure, Lambda errors,\nRDS CPU; log metric filters; custom HabitLoop metrics", fill="#e8f1ff", size=12)
box(1280, 845, 390, 70, "SNS topic: habitloop-alerts", "email subscription: see docs (confirmation status\nstated in the observability documentation)", fill="#e8f1ff", size=12)

# ---- trust boundary notes
add('<text x="20" y="900" font-size="12" font-weight="700" fill="#7f1d1d">Trust boundaries (red markers)</text>')
add('<text x="20" y="918" font-size="11.5" fill="#7f1d1d">1. Internet to Web Function / ALB</text>')
add('<text x="20" y="934" font-size="11.5" fill="#7f1d1d">2. Public tier to application tier</text>')
add('<text x="20" y="950" font-size="11.5" fill="#7f1d1d">3. Application tier to data tier</text>')
add('<text x="20" y="966" font-size="11.5" fill="#7f1d1d">4. VPC to regional AWS APIs</text>')

# ---- arrows (short, non-crossing; long flows are described inside the boxes)
arrow(95, 380, 215, 150, "HTTPS (AWS-managed cert)", "#1f4e9c", lx=40, ly=300, anchor="start")
add('<polyline points="570,115 640,115 640,345" fill="none" stroke="#1f4e9c" stroke-width="2" marker-end="url(#a-1f4e9c)"/>')
add('<text x="650" y="235" font-size="11" fill="#1f4e9c" paint-order="stroke" stroke="#fff" stroke-width="4">HTTPS, project CA pinned,</text>')
add('<text x="650" y="249" font-size="11" fill="#1f4e9c" paint-order="stroke" stroke="#fff" stroke-width="4">host name verified</text>')
arrow(170, 515, 262, 405, "HTTPS, signed events", "#1f4e9c", lx=40, ly=470, anchor="start")
arrow(385, 220, 395, 220, "", "#6b7280", dash=True)
arrow(300, 190, 300, 170, "", "#6b7280", dash=True)
arrow(420, 445, 420, 515, "HTTP 8001-8006", "#0f766e", lx=430, ly=486, anchor="start")
arrow(280, 665, 280, 870, "5432 TLS + IAM token", "#0f766e", lx=290, ly=770, anchor="start")
arrow(1215, 570, 1280, 400, "PutEvents / SQS", "#b45309", lx=1250, ly=500)
arrow(1215, 600, 1280, 462, "", "#b45309")
arrow(1215, 540, 1280, 335, "", "#0f766e")
arrow(1220, 400, 1280, 267, "", "#1f4e9c")
arrow(1475, 830, 1475, 845, "", "#9d174d")
add('<text x="1485" y="842" font-size="11" fill="#9d174d">alarm actions</text>')
# trust-boundary markers
for n, (cx, cy) in enumerate([(205, 150), (215, 483), (215, 835), (1265, 700)], 1):
    add(f'<circle cx="{cx}" cy="{cy}" r="11" fill="#7f1d1d"/><text x="{cx}" y="{cy + 4}" font-size="12" font-weight="700" fill="#fff" text-anchor="middle">{n}</text>')

# ---- footnotes
add('<text x="20" y="1190" font-size="12" font-weight="700" fill="#111">Not shown / not deployed:</text>')
add('<text x="20" y="1208" font-size="11.5" fill="#333">CloudFront and S3 static hosting (blocked by AWS account verification); WAF (not available on the regional endpoint); Multi-AZ RDS; end-to-end TLS to the tasks.</text>')
add('<text x="20" y="1226" font-size="11.5" fill="#333">The ALB reachability console warning is present; its cause is unconfirmed (routes, NACLs and target health are correct and the tested paths work).</text>')
add("</svg>")

path = pathlib.Path(__file__).with_name("habitloop-aws-network.svg")
path.write_text("\n".join(out), encoding="utf-8")
print("wrote", path)
