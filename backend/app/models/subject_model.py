from datetime import datetime
from pydantic import Field

from app.models.base import MongoBaseModel, utc_now


class SubjectModel(MongoBaseModel):
    map_id: str = Field(..., examples=["TH10"])
    name: str = Field(..., examples=["Tin học"])
    filePath: str | None = ""
    classMapId: str = Field(..., examples=["10"])
    description: str | None = None
    createdAt: datetime = Field(default_factory=utc_now)
    updatedAt: datetime = Field(default_factory=utc_now)
