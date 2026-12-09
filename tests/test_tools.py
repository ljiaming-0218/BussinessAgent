import pytest
from pydantic import ValidationError

from agent.tools import OrderLookupRequest, OrderLookupResult


@pytest.mark.parametrize("payload", [{"suffix": "123"}, {"suffix": "ABCD"}, {"shop_id": "other-shop"}])
def test_order_lookup_rejects_invalid_suffix_or_untrusted_scope(payload):
    with pytest.raises(ValidationError):
        OrderLookupRequest.model_validate(payload)


def test_order_lookup_rejects_invalid_candidate_suffix():
    with pytest.raises(ValidationError):
        OrderLookupResult(candidate_suffixes=("123456",))
