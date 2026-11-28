from habitloop_common.testing import StandardServiceSmoke, generate_es256_keypair
from hl_analytics.main import create_app


class TestAnalyticsServiceSmoke(StandardServiceSmoke):
    slug = "analytics"
    create_app = staticmethod(create_app)
    uses_database = False
    uses_dynamodb = True

    def extra_live_env(self) -> dict[str, str]:
        # readiness also requires verification material (a public key only; never signing material)
        return {"HL_JWT_PUBLIC_KEY_PEM": generate_es256_keypair()[1]}
