"""Settings that would leave the service unable to work are refused at startup."""

import pytest
from pydantic import ValidationError

from app.config import Settings


@pytest.mark.parametrize("name", ["top_k", "max_upload_mb", "claude_max_tokens"])
@pytest.mark.parametrize("value", [0, -1])
def test_counts_below_one_are_refused(name, value):
    # TOP_K=0 answered every question with "the documents do not contain an answer" without
    # retrieving anything, and MAX_UPLOAD_MB=0 refused every upload as too large.
    with pytest.raises(ValidationError, match=name):
        Settings(**{name: value})
