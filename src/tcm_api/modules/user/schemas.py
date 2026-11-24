from __future__ import annotations

from pydantic import BaseModel


class ProfileUpdate(BaseModel):
    display_name: str


class PasswordChange(BaseModel):
    old_password: str
    new_password: str
