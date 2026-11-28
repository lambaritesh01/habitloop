from habitloop_common.testing import StandardServiceSmoke, generate_es256_keypair
from hl_user.main import create_app


class TestUserServiceSmoke(StandardServiceSmoke):
    slug = "user"
    create_app = staticmethod(create_app)
    uses_database = True
    uses_dynamodb = False

    def extra_live_env(self) -> dict[str, str]:
        # Readiness also requires a usable signing key (generated in memory, never persisted).
        return {"HL_JWT_PRIVATE_KEY_PEM": generate_es256_keypair()[0]}
