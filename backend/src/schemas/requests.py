from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, StringConstraints
from typing import Annotated

from src.constants.workflow import Decision

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Login(Request):
    email: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    password: Annotated[str, StringConstraints(min_length=1, max_length=200)]


class Import(Request):
    # 允许携带来源谱系别名（replaces / source_key 等），由服务层兜底解析。
    model_config = ConfigDict(extra="allow")
    name: Name
    csv: Annotated[str, StringConstraints(min_length=1, max_length=1_000_000)]
    source_key: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)] | None = None
    replaces_dataset_id: Annotated[str, StringConstraints(min_length=36, max_length=36)] | None = None


class CorrectionRequest(Request):
    name: Name | None = None
    csv: Annotated[str, StringConstraints(min_length=1, max_length=1_000_000)]
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] | None = None


class RunRequest(Request):
    dataset_id: Annotated[str, StringConstraints(min_length=36, max_length=36)]
    label: Name
    parameter: FiniteFloat


class ReviewRequest(Request):
    decision: Decision
    samples: Annotated[list[Annotated[str, StringConstraints(min_length=1, max_length=120)]], Field(max_length=500)]
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=1000)]
