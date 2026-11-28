import pandas as pd
import pytest

from mide.business.customers import (
    churn_risk,
    customer_table,
    rfm_segments,
    segment_summary,
)


@pytest.fixture
def sales(demo_data):
    return pd.read_csv(demo_data["sales"])


@pytest.fixture
def toy():
    rows = []
    # A: frequent, recent, big spender. B: one old small order. C: used to buy weekly, gone.
    for d in pd.date_range("2024-01-01", "2024-12-30", freq="7D"):
        rows.append(("A", d, 100.0))
    rows.append(("B", pd.Timestamp("2024-01-05"), 5.0))
    for d in pd.date_range("2024-01-01", "2024-03-01", freq="7D"):
        rows.append(("C", d, 20.0))
    rows.append(("D", pd.Timestamp("2024-12-31"), 10.0))
    df = pd.DataFrame(rows, columns=["customer_id", "date", "amount"])
    df["order_id"] = range(len(df))
    return df


def test_customer_table_values(toy):
    t = customer_table(toy)
    assert t.loc["A", "frequency"] == 53
    assert t.loc["A", "recency_days"] == 1
    assert t.loc["B", "recency_days"] == (pd.Timestamp("2024-12-31") - pd.Timestamp("2024-01-05")).days
    assert t.loc["C", "typical_gap_days"] == pytest.approx(7.0)
    assert pd.isna(t.loc["B", "typical_gap_days"])
    assert t["monetary"].sum() == pytest.approx(toy["amount"].sum())


def test_rfm_segments_are_coherent(toy):
    rfm = rfm_segments(toy)
    assert rfm.loc["A", "segment"] == "Champions"
    assert rfm.loc["B", "segment"] in {"Hibernating", "Needs attention"}
    assert rfm.loc["D", "r_score"] == 5
    assert rfm[["r_score", "f_score", "m_score"]].min().min() >= 1
    assert rfm[["r_score", "f_score", "m_score"]].max().max() <= 5


def test_churn_orders_customers(toy):
    report = churn_risk(toy)
    s = report.scores["risk"]
    assert s["C"] > 0.9 > s["A"]
    assert s["A"] < 0.1
    assert "C" in report.high_risk
    assert report.revenue_at_risk >= toy[toy.customer_id == "C"]["amount"].sum()
    assert ((s >= 0) & (s <= 1)).all()


def test_demo_segments(sales):
    rfm = rfm_segments(sales)
    assert len(rfm) == sales["customer_id"].nunique()
    summary = segment_summary(rfm)
    assert summary["revenue_share_pct"].sum() == pytest.approx(100, abs=0.5)
    # Top-scoring group should out-earn the bottom group per customer.
    top = rfm[rfm.segment == "Champions"]["monetary"].mean()
    low = rfm[rfm.segment.isin(["Hibernating", "At risk"])]["monetary"].mean()
    assert top > low


def test_demo_churn_report(sales):
    report = churn_risk(sales)
    assert len(report.scores) == sales["customer_id"].nunique()
    assert report.notes and report.revenue_at_risk >= 0


def test_empty_input_raises():
    with pytest.raises(ValueError):
        customer_table(pd.DataFrame({"customer_id": [], "date": [], "amount": []}))


def test_segment_labels_cover_every_segment(sales):
    from mide.business.customers import SEGMENT_LABELS, segment_label

    assert set(rfm_segments(sales).segment) <= set(SEGMENT_LABELS)
    for name, texts in SEGMENT_LABELS.items():
        assert segment_label(name, "en") == name
        assert segment_label(name, "fr") == texts["fr"]
        assert segment_label(name, "xx") == texts["fr"]
    assert segment_label("Other", "fr") == "Other"


def test_same_day_orders_count_as_one_visit_for_churn():
    # A bought twice on the same day, B weekly. Two same-day orders are one visit, so
    # A has no measured rhythm (population median used), not a 0-day gap that would
    # flag a normal 14-day silence as high churn risk.
    df = pd.DataFrame({
        "customer_id": ["A", "A", "B", "B", "B", "C"],
        "date": ["2026-01-01", "2026-01-01", "2026-01-01", "2026-01-08", "2026-01-15",
                 "2026-01-10"],
        "amount": [10.0] * 6,
        "order_id": [1, 2, 3, 4, 5, 6],
    })
    table = customer_table(df)
    assert table.loc["A", "frequency"] == 2  # still two orders for RFM
    assert table.loc["A", "purchase_days"] == 1
    assert pd.isna(table.loc["A", "typical_gap_days"])
    assert table.loc["B", "typical_gap_days"] == pytest.approx(7.0)

    report = churn_risk(df)
    assert report.scores.loc["A", "expected_gap_days"] == pytest.approx(7.0)
    assert report.scores.loc["A", "risk_level"] != "high"
    assert "A" not in report.high_risk


def test_typical_gap_uses_distinct_purchase_days():
    # Orders on days 0, 0, 10 and 20: rhythm is 10 days, not 20 / 3.
    df = pd.DataFrame({
        "customer_id": ["A"] * 4,
        "date": ["2026-01-01", "2026-01-01", "2026-01-11", "2026-01-21"],
        "amount": [5.0] * 4,
        "order_id": [1, 2, 3, 4],
    })
    assert customer_table(df).loc["A", "typical_gap_days"] == pytest.approx(10.0)
