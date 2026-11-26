from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, constr

EdgeList = list[Annotated[str, constr(strip_whitespace=True, min_length=1, max_length=64)]]


class AlternativeSpec(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    id: Annotated[str, constr(strip_whitespace=True, min_length=1, max_length=64)]
    edges: EdgeList = Field(min_length=1, max_length=8)


class SwitchPlanCreate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    run_id: int = Field(gt=0)
    material_total: int = Field(ge=0, le=10_000)
    alternatives: list[AlternativeSpec] = Field(max_length=500)


class DrawCreate(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    seam_id: str = Field(min_length=1, max_length=64)
    version: int = Field(ge=1)


class InventoryUpdate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    material_total: int = Field(ge=0, le=10_000)
