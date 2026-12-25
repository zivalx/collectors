"""Records the Fear & Greed connectors return."""

from pydantic import BaseModel, ConfigDict, Field, field_validator


class FearGreedReading(BaseModel):
    model_config = ConfigDict(frozen=True)

    value: float = Field(allow_inf_nan=False)
    # extreme_fear | fear | neutral | greed | extreme_greed
    rating: str | None
    previous_value: float | None = Field(allow_inf_nan=False)
    change: float | None

    @field_validator("rating")
    @classmethod
    def _normalise_rating(cls, rating: str | None) -> str | None:
        if rating is None:
            return None
        return rating.strip().lower().replace(" ", "_") or None
