import pytest

from llm_gateway.retry_report import retry_report

ATTEMPTS = [
    {"request_id": "r1", "caller": "a"},
    {"request_id": "r1", "caller": "a"},
    {"request_id": "r1", "caller": "a"},
    {"request_id": "r2", "caller": "a"},
    {"request_id": "r3", "caller": "b"},
]


def test_amplification() -> None:
    report = retry_report(ATTEMPTS)
    assert report.requests == 3
    assert report.attempts == 5
    assert report.amplification == pytest.approx(5 / 3)
    assert report.retry_share == pytest.approx(0.4)


def test_caller_order_worst_first() -> None:
    report = retry_report(ATTEMPTS)
    assert report.callers[0].caller == "a"
    assert report.callers[0].amplification == pytest.approx(2.0)


def test_no_retries() -> None:
    report = retry_report([{"request_id": "x", "caller": "a"}])
    assert report.retry_share == 0.0


def test_missing_request_rejected() -> None:
    with pytest.raises(ValueError, match="request_id"):
        retry_report([{"caller": "a"}])


def test_empty_attempts() -> None:
    report = retry_report([])
    assert report.requests == 0
    assert report.amplification is None
    assert report.retry_share is None
    assert report.to_markdown().count("n/a") == 2


@pytest.mark.parametrize("invalid", [None, "", " \t", False, True, 1.5, [], {}])
def test_invalid_id_rejected_even_with_fallback(invalid: object) -> None:
    with pytest.raises(ValueError, match="request_id"):
        retry_report([{"request_id": invalid, "id": "fallback"}])


def test_ids_are_typed_and_scoped_to_caller() -> None:
    report = retry_report(
        iter(
            [
                {"caller": "b", "request_id": 7},
                {"caller": " a ", "id": 7},
                {"caller": "a", "request_id": "7"},
                {"caller": "a", "request_id": 7},
            ]
        )
    )
    assert (report.requests, report.attempts) == (3, 4)
    assert report.retry_share == pytest.approx(0.25)
    first, second = report.callers
    assert first.to_dict() == {
        "caller": "a",
        "requests": 2,
        "attempts": 3,
        "amplification": 1.5,
        "retry_share": pytest.approx(1 / 3),
    }
    assert second.retry_share == 0.0
    assert "| a | 2 | 3 | 1.50x | 33.3% |" in report.to_markdown()


def test_markdown_keeps_caller_on_one_row_and_omits_request_ids() -> None:
    report = retry_report(
        [
            {"caller": "z", "id": "private-id"},
            {"caller": "a|\n<b>", "id": "private-id"},
        ]
    )
    markdown = report.to_markdown()
    assert markdown.splitlines()[-2:] == [
        "| a&#124; &#60;b&#62; | 1 | 1 | 1.00x | 0.0% |",
        "| z | 1 | 1 | 1.00x | 0.0% |",
    ]
    assert "private-id" not in markdown
    assert "private-id" not in str(report.to_dict())
