"""Shared fixtures."""

from datetime import UTC, datetime
from functools import partial

import pytest

from video_summarizer import webapp


# Fixture runs are dated (out/agents/2026-08-20-…); pin the manifest clock near them so
# retirement (news 3 d / rest 14 d) never ages them out as the real date moves on.
MANIFEST_NOW = datetime(2026, 8, 27, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _pinned_manifest_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(webapp, 'list_manifest', partial(webapp.list_manifest, now=MANIFEST_NOW))
