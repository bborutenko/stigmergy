from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    PLANNER_MODEL: str
    GENERAL_MODEL: str
    BUILDER_MODEL: str
    JUDGER_MODEL: str
    API_PROVIDER: str
    API_KEY: str

    # The builder's build loop: how many repairs one attempt may spend and how
    # long one sandboxed authoring pass may run. BUILD_MAX_ATTEMPTS is the
    # static-graph retry allowance for a whole build, not a per-attempt one.
    BUILD_MAX_REPAIRS: int = Field(default=5, ge=1)
    BUILD_MAX_ATTEMPTS: int = Field(default=3, ge=1)
    SANDBOX_TIMEOUT_S: float = Field(default=20.0, gt=0)

    @property
    def planner_model(self) -> str:
        return self.API_PROVIDER + ":" + self.PLANNER_MODEL

    @property
    def general_model(self) -> str:
        # The General worker can use a cheaper model
        return self.API_PROVIDER + ":" + self.GENERAL_MODEL

    @property
    def builder_model(self) -> str:
        # The Builder writes graph.py, so it can use a stronger model
        return self.API_PROVIDER + ":" + self.BUILDER_MODEL

    @property
    def judger_model(self) -> str:
        # The Judger validates the whole run against the plan
        return self.API_PROVIDER + ":" + self.JUDGER_MODEL


st = Settings()
