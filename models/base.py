from typing import Any, Self

from pydantic import BaseModel, ConfigDict


class StrictModel(BaseModel):
    """Project-wide base for typed contracts.

    `extra="forbid"` enforces that we never silently swallow fields that
    don't belong; `strict=True` blocks Pydantic's permissive coercion so
    that `int` fields refuse strings, etc.
    """

    model_config = ConfigDict(extra="forbid", strict=True, frozen=False)

    @classmethod
    def from_trusted(cls, values: dict[str, Any]) -> Self:
        """Build an instance without validation or `model_post_init`.

        For hot paths (tens of thousands of objects per request) whose values
        come from already-validated rows or are derived from them. `values`
        must hold every field, in field order; the result then compares and
        dumps exactly like a validated instance.
        """
        obj = cls.__new__(cls)
        object.__setattr__(obj, "__dict__", values)
        object.__setattr__(obj, "__pydantic_fields_set__", set(values))
        object.__setattr__(obj, "__pydantic_extra__", None)
        object.__setattr__(obj, "__pydantic_private__", None)
        return obj
