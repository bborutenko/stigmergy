from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    PLANNER_MODEL: str
    GENERAL_MODEL: str
    API_PROVIDER: str
    API_KEY: str

    @property
    def planner_model(self) -> str:
        return self.API_PROVIDER + ":" + self.PLANNER_MODEL

    @property
    def general_model(self) -> str:
        # The General worker can use a cheaper model
        return self.API_PROVIDER + ":" + self.GENERAL_MODEL


st = Settings()