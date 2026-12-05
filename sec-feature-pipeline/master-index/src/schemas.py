"""Domain constants and records for the master-index microservice."""

from pydantic import BaseModel, ConfigDict, Field

#: The SEC form this service discovers.
FORM_TYPE = '4'


class PollEvent(BaseModel):
    """The scheduler's event for one poll; the catch-up schedule sets ``num_pages`` to read further back."""

    model_config = ConfigDict(strict=True, frozen=True)

    num_pages: int | None = Field(None, gt=0)
