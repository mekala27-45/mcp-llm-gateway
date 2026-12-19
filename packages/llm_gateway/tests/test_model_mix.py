import pytest

from llm_gateway.model_mix import model_mix_report

RECORDS = [{"model": "small", "tokens": 100}] * 8 + [{"model": "large", "tokens": 5000}] * 2


def test_mix_shares() -> None:
    report = model_mix_report(RECORDS)
    assert report.requests == 10
    assert report.tokens == 10800
    assert report.request_share("large") == pytest.approx(0.2)
    assert report.token_share("large") == pytest.approx(10000 / 10800)


def test_token_heavy_named() -> None:
    assert model_mix_report(RECORDS).token_heavy == ("large",)


def test_models_sorted_by_tokens() -> None:
    assert model_mix_report(RECORDS).models[0].model == "large"


def test_bad_record_rejected() -> None:
    with pytest.raises(ValueError, match="model"):
        model_mix_report([{"tokens": 10}])


def test_empty_records() -> None:
    report = model_mix_report([])
    assert report.requests == 0
    assert report.request_share("large") is None
