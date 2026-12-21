"""контракты категорий обычных досок"""

from pydantic import BaseModel, ConfigDict, Field


class Category(BaseModel):
    id: int
    title: str


class CategoryManagement(Category):
    position: int


class CategoryInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str = Field(min_length=1, max_length=1000)
    position: int = Field(default=0, ge=-2147483648, le=2147483647)


class CategoryAssignment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category_id: int | None = Field(ge=1, le=9223372036854775807)
