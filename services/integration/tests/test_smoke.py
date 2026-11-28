from habitloop_common.testing import StandardServiceSmoke, generate_es256_keypair
from hl_integration.main import create_app


class TestIntegrationServiceSmoke(StandardServiceSmoke):
    slug = "integration"
    create_app = staticmethod(create_app)
    uses_database = True
    uses_dynamodb = False

    def extra_live_env(self) -> dict[str, str]:
        # readiness also needs verification material (public key only) and the partner signing key
        return {
            "HL_JWT_PUBLIC_KEY_PEM": generate_es256_keypair()[1],
            "HL_PARTNER_MASTER_KEY": "smoke-master-key-0123456789-abcdefghijklmnop",
        }
