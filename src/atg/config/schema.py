"""Pydantic models for the run configuration (the YAML schema)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from atg.config.parsing import StageSpec, compile_stages, parse_duration


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GoodputConfig(_Model):
    """SLO thresholds; goodput = fraction of transactions meeting all of them."""

    ttft: str | float | None = None
    tx_latency: str | float | None = None

    def ttft_seconds(self) -> float | None:
        return parse_duration(self.ttft) if self.ttft is not None else None

    def tx_latency_seconds(self) -> float | None:
        return parse_duration(self.tx_latency) if self.tx_latency is not None else None


class PrometheusConfig(_Model):
    port: int = 9464
    host: str = "127.0.0.1"


class UiConfig(_Model):
    port: int = 8787
    host: str = "127.0.0.1"
    hold: bool = False  # keep serving after the run finishes (Ctrl-C to exit)


class OtlpConfig(_Model):
    endpoint: str                      # collector base URL; /v1/metrics is appended
    interval: str | float = "10s"

    def interval_seconds(self) -> float:
        return parse_duration(self.interval)


class RunConfig(_Model):
    name: str = "run"
    seed: int = 0
    workers: int | Literal["auto"] = 1
    output_dir: str = "out"
    outputs: list[Literal["console", "json", "jsonl"]] = ["console", "json", "jsonl"]
    goodput: GoodputConfig | None = None
    modules: list[str] = Field(default_factory=list)
    prometheus: PrometheusConfig | None = None
    otlp: OtlpConfig | None = None
    ui: UiConfig | None = None


class CredentialsConfig(_Model):
    """Exactly one credential source; generic across providers (design §6)."""

    api_key: str | None = None
    api_key_env: str | None = None
    token: str | None = None
    headers: dict[str, str] | None = None
    aws_profile: str | None = None
    command: str | None = None
    provider: str | None = None  # "module:factory" for custom providers
    header_name: str = "Authorization"
    scheme: str = "Bearer"
    region: str | None = None


class UserConfig(_Model):
    id: str
    credentials: CredentialsConfig | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)


class UserPoolConfig(_Model):
    users: list[UserConfig] | None = None
    template: UserConfig | None = None
    count: int | None = None
    lease: Literal["round_robin", "random", "exclusive"] = "round_robin"

    @model_validator(mode="after")
    def _check(self) -> UserPoolConfig:
        if self.users is None and self.template is None:
            raise ValueError("user pool needs either 'users' or 'template' + 'count'")
        if self.template is not None and not self.count:
            raise ValueError("'template' requires 'count'")
        return self


class TargetConfig(_Model):
    model_config = ConfigDict(extra="allow")  # adapter-specific options pass through

    type: str


class LoadConfig(_Model):
    mode: Literal["open", "closed"] = "open"
    burstiness: float = 0.0  # 0 = constant spacing, 1 = Poisson, >1 = smoother than Poisson
    max_vus: int = 1000
    stages: list[dict[str, Any]]

    def compiled_stages(self) -> list[StageSpec]:
        return compile_stages(self.stages, self.mode)


class CaseSourceConfig(_Model):
    name: str = "default"
    weight: float = 1.0
    dataset: dict[str, Any] | None = None  # {path: file.jsonl|file.csv}
    inline: list[dict[str, Any]] | None = None
    factory: str | None = None  # "module:callable" -> iterable of case dicts
    map: dict[str, str] = Field(default_factory=dict)  # case field <- "$.dataset_field"

    @model_validator(mode="after")
    def _check(self) -> CaseSourceConfig:
        if sum(x is not None for x in (self.dataset, self.inline, self.factory)) != 1:
            raise ValueError("case source needs exactly one of dataset/inline/factory")
        return self


class SamplingConfig(_Model):
    order: Literal["sequential", "shuffle", "random"] = "sequential"
    seed: int | None = None
    replacement: bool = True
    on_exhausted: Literal["stop", "hold"] = "stop"


class CasesConfig(_Model):
    sources: list[CaseSourceConfig]
    sampling: SamplingConfig = Field(default_factory=SamplingConfig)
    trials: int = 1


class SimStopConfig(_Model):
    max_turns: int = 10
    stop_token: str = "###STOP###"
    max_errors: int = 3
    timeout: str | float = "120s"

    def timeout_seconds(self) -> float:
        return parse_duration(self.timeout)


class SimModelConfig(_Model):
    base_url: str
    name: str
    api_key: str | None = None
    api_key_env: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)


class SimulatedUserConfig(_Model):
    model: SimModelConfig | None = None
    persona: str | None = None
    first_speaker: Literal["user"] = "user"
    fixed_turns: list[Any] | None = None  # str or {text, delay}
    stop: SimStopConfig = Field(default_factory=SimStopConfig)
    token_budget: int | None = None

    @model_validator(mode="after")
    def _check(self) -> SimulatedUserConfig:
        if self.model is not None and self.token_budget is None:
            raise ValueError("simulated_user.token_budget is required when an LLM model is set")
        return self


class ScenarioConfig(_Model):
    name: str
    target: str
    transaction: str = "invoke"  # builtin name or "module:function"
    user_pool: str | None = None
    load: LoadConfig
    cases: CasesConfig | None = None
    simulated_user: SimulatedUserConfig | None = None
    timeout: str | float = "300s"

    def timeout_seconds(self) -> float:
        return parse_duration(self.timeout)


class Config(_Model):
    run: RunConfig = Field(default_factory=RunConfig)
    targets: dict[str, TargetConfig]
    user_pools: dict[str, UserPoolConfig] = Field(default_factory=dict)
    scenarios: list[ScenarioConfig]

    @model_validator(mode="after")
    def _check_refs(self) -> Config:
        for sc in self.scenarios:
            if sc.target not in self.targets:
                raise ValueError(f"scenario {sc.name!r} references unknown target {sc.target!r}")
            if sc.user_pool is not None and sc.user_pool not in self.user_pools:
                raise ValueError(
                    f"scenario {sc.name!r} references unknown user_pool {sc.user_pool!r}"
                )
        names = [sc.name for sc in self.scenarios]
        if len(set(names)) != len(names):
            raise ValueError("scenario names must be unique")
        return self
