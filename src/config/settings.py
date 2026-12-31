from pathlib import Path, PurePosixPath
from typing import Annotated, Any, Literal
from uuid import uuid4

from pydantic import AliasChoices, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# The repository's own .env, resolved from this file rather than the process
# cwd: the MCP server runs inside someone else's workspace and must still read
# its own configuration, never a .env from that workspace.
_REPO_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_REPO_ROOT / ".env", env_file_encoding="utf-8"
    )

    PLANNER_MODEL: str
    GENERAL_MODEL: str
    BUILDER_MODEL: str
    JUDGER_MODEL: str
    API_PROVIDER: str
    API_KEY: str
    # Optional OpenAI-compatible endpoint base URL (e.g. OpenCode Go). Empty
    # keeps the provider's default endpoint and the original client kwargs.
    API_BASE_URL: str = ""

    # The builder's build loop: how many repairs one attempt may spend and how
    # long one sandboxed authoring pass may run. BUILD_MAX_ATTEMPTS is the
    # static-graph retry allowance for a whole build, not a per-attempt one.
    BUILD_MAX_REPAIRS: int = Field(default=5, ge=1)
    BUILD_MAX_ATTEMPTS: int = Field(default=3, ge=1)
    SANDBOX_TIMEOUT_S: float = Field(default=20.0, gt=0)

    # How many LangGraph steps one dynamic-graph run may take before it is
    # reported as a recursion failure. The static graph itself runs a handful of
    # nodes per attempt, so its own bound is separate and much smaller.
    GRAPH_RECURSION_LIMIT: int = Field(default=30, ge=1)

    # The folder the run works on: the agents' file tools and the custom tools'
    # relative paths hang off it. The CLI sets this before any agent is built,
    # so a value here is the fallback.
    WORKSPACE_ROOT: str = "."

    # Where the shell tool runs. "local" executes on the host as before; "docker"
    # executes inside an already-running container whose working directory is
    # bind-mounted from WORKSPACE_ROOT. Settings only describes the choice and
    # validates the configuration; the Docker checks live in the backend.
    EXEC_BACKEND: Annotated[
        Literal["local", "docker"],
        Field(
            default="local",
            validation_alias=AliasChoices(
                "STIGMERGY_EXEC_BACKEND", "EXEC_BACKEND", "exec_backend"
            ),
        ),
    ] = "local"
    DOCKER_CONTAINER: Annotated[
        str,
        Field(
            default="",
            validation_alias=AliasChoices(
                "STIGMERGY_DOCKER_CONTAINER", "DOCKER_CONTAINER", "docker_container"
            ),
        ),
    ] = ""
    DOCKER_WORKDIR: Annotated[
        str,
        Field(
            default="/testbed",
            validation_alias=AliasChoices(
                "STIGMERGY_DOCKER_WORKDIR", "DOCKER_WORKDIR", "docker_workdir"
            ),
        ),
    ] = "/testbed"
    DOCKER_TIMEOUT_S: Annotated[
        int,
        Field(
            default=120,
            ge=1,
            validation_alias=AliasChoices(
                "STIGMERGY_DOCKER_TIMEOUT_S", "DOCKER_TIMEOUT_S", "docker_timeout_s"
            ),
        ),
    ] = 120

    # The SQLite database that holds runs, attempts and their artifacts. A
    # relative path resolves against the workspace root.
    DB_PATH: str = ".stigmergy/stigmergy.db"

    # Application logging: the minimum level written to the log file, and the
    # rotation bounds for that file. An invalid level is a settings error.
    LOG_LEVEL: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    LOG_MAX_BYTES: int = Field(default=5_000_000, ge=1)
    LOG_BACKUP_COUNT: int = Field(default=5, ge=0)

    @model_validator(mode="after")
    def _validate_docker_backend(self) -> "Settings":
        """Require a container and a safe absolute workdir in docker mode."""
        if self.EXEC_BACKEND != "docker":
            return self
        if not self.DOCKER_CONTAINER.strip():
            msg = (
                "DOCKER_CONTAINER must be set to a non-empty container name "
                "when EXEC_BACKEND='docker'"
            )
            raise ValueError(msg)
        workdir = self.DOCKER_WORKDIR
        if "\\" in workdir:
            msg = f"DOCKER_WORKDIR must be a POSIX path, got {workdir!r}"
            raise ValueError(msg)
        if not workdir.startswith("/"):
            msg = f"DOCKER_WORKDIR must be an absolute path, got {workdir!r}"
            raise ValueError(msg)
        parts = PurePosixPath(workdir).parts
        if ".." in parts:
            msg = f"DOCKER_WORKDIR must not contain '..', got {workdir!r}"
            raise ValueError(msg)
        if workdir.strip("/") == "":
            msg = "DOCKER_WORKDIR must not be the filesystem root '/'"
            raise ValueError(msg)
        return self

    @property
    def model_client_kwargs(self) -> dict[str, Any]:
        """Keyword arguments for ``init_chat_model``.

        Always carries the API key. With an ``API_BASE_URL`` set it also points
        the client at that endpoint and adds the OpenCode Go session header
        (a fresh per-model-instance id) and a User-Agent.
        """
        kwargs: dict[str, Any] = {"api_key": self.API_KEY}
        if self.API_BASE_URL:
            kwargs["base_url"] = self.API_BASE_URL
            kwargs["default_headers"] = {
                "x-opencode-session": f"ses_{uuid4().hex}",
                "User-Agent": "stigmergy/1.0",
            }
        return kwargs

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

    @property
    def workspace_root(self) -> Path:
        """The configured working folder as an absolute path."""
        return Path(self.WORKSPACE_ROOT).expanduser().resolve()


st = Settings()
