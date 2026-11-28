from habitloop_common.testing import StandardServiceSmoke, generate_es256_keypair
from hl_challenge.main import create_app


class TestChallengeServiceSmoke(StandardServiceSmoke):
    slug = "challenge"
    create_app = staticmethod(create_app)
    uses_database = True
    uses_dynamodb = False

    def extra_live_env(self) -> dict[str, str]:
        # Readiness also requires verification material (a public key only; never signing material).
        return {"HL_JWT_PUBLIC_KEY_PEM": generate_es256_keypair()[1]}
