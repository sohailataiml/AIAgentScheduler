"""API request and response contracts.

These are the only shapes the HTTP surface exposes: database models never leak
into a payload. Field names are camelCase on the wire so the generated
TypeScript client is idiomatic on both sides.
"""

from yuno.api.schemas.base import ApiModel, Page

__all__ = ["ApiModel", "Page"]
