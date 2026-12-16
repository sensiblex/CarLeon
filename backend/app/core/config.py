from pathlib import Path

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    APP_NAME: str = "CarLeon API"
    APP_ENV: str = "dev"
    API_KEY: str = "change-me"

    DATABASE_URL: str = "postgresql+psycopg://carleon:carleon@localhost:5432/carleon"

    CHAIN_JSON_PATH: Path = Path("./data/blockchain.json")
    NODE_ID: str = Field(default="node-local", min_length=1)
    NETWORK_ID: str = Field(default="carleon-demo-v1", min_length=1)
    PEERS_JSON: str = "[]"
    PEER_REQUEST_TIMEOUT_SECONDS: float = Field(default=3.0, gt=0, le=60)
    PEERS_STORE_PATH: Path | None = None
    SYNC_POLL_SECONDS: float = Field(default=5.0, ge=0, le=3600)

    # Начальный лидер сети и размер кворума; после выборов лидер может измениться
    LEADER_NODE_ID: str | None = None
    CONSENSUS_QUORUM: int = Field(default=2, ge=1, le=100)
    CONSENSUS_VOTE_TIMEOUT_SECONDS: float = Field(default=2.0, gt=0, le=60)


    @model_validator(mode="after")
    def validate_security_configuration(self):
        if self.APP_ENV.lower() in {"prod", "production"}:
            if self.API_KEY == "change-me" or len(self.API_KEY) < 24:
                raise ValueError(
                    "В production необходимо задать API_KEY длиной не менее 24 символов"
                )
        return self


settings = Settings()
