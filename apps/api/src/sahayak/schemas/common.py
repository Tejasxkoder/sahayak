from __future__ import annotations

from typing import Annotated

from pydantic import AfterValidator, EmailStr, StringConstraints

# Names are trimmed before the length check, so "  " is rejected rather than stored.
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=120)]
PersonName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]

# Emails are compared lower-cased everywhere, so they are stored that way.
Email = Annotated[EmailStr, AfterValidator(lambda value: value.lower())]

# Length limits only. Forcing symbols or digits makes people choose worse passwords.
Password = Annotated[str, StringConstraints(min_length=10, max_length=128)]
