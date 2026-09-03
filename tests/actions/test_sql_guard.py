"""Regression coverage for trusted Action SQL structural guards."""

import pytest

from oda.abox.actions.sql_guard import validate_action_sql
from oda.errors import OdaError


def test_write_action_allows_an_insert_but_rejects_select_into() -> None:
    validate_action_sql(
        "INSERT INTO public.membership (playlist_id, track_id) VALUES (:id, :track_id) ON CONFLICT DO NOTHING",
        write=True,
    )
    with pytest.raises(OdaError, match="requires one supported"):
        validate_action_sql("SELECT * INTO TEMPORARY copied_tracks FROM public.track", write=False)
