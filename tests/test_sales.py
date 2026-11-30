import pandas as pd
import pytest

from mide.business.sales import (
    daily_series,
    detect_seasonality,
    forecast_sales,
    product_names,
    product_ranking,
    sales_trend,
)


@pytest.fixture
def sales(demo_data):
    return pd.read_csv(demo_data["sales"])


def test_daily_series_is_continuous(sales):
    s = daily_series(sales)
    assert s.index.is_monotonic_increasing
    assert len(s) == (s.index[-1] - s.index[0]).days + 1
    assert s.sum() == pytest.approx(sales["amount"].sum())


def test_forecast_horizons_and_sanity(sales):
    fc = forecast_sales(sales)
    assert set(fc.totals) == {30, 60, 90}
    assert len(fc.daily) == 90
    assert (fc.daily >= 0).all()
    assert fc.totals[30] < fc.totals[60] < fc.totals[90]
    assert fc.daily.index[0] == pd.to_datetime(sales["date"]).max() + pd.Timedelta(days=1)
    # Demo data grows ~25%/yr and peaks in Dec: Jan 2025 should not collapse.
    last30 = fc.previous_totals[30]
    assert 0.5 * last30 < fc.totals[30] < 2.5 * last30
    assert any("anomalous" in n for n in fc.notes)


def test_forecast_note_uses_proper_plural(sales):
    import re

    [note] = [n for n in forecast_sales(sales).notes if "anomalous" in n]
    assert "(s)" not in note
    count = int(note.split()[0])
    assert re.fullmatch(rf"{count} anomalous days? excluded from the fit\.", note)
    assert note.startswith(f"{count} anomalous day{'' if count == 1 else 's'} ")


def test_forecast_needs_history(sales):
    with pytest.raises(ValueError):
        forecast_sales(sales.head(20))


def test_product_ranking_finds_top_and_flop(sales):
    rank = product_ranking(sales, n=2)
    assert rank["top"].index[0] == "P001"
    assert rank["flop"].index[0] == "P009"
    assert rank["top"]["share_pct"].iloc[0] > rank["flop"]["share_pct"].iloc[0]


def test_product_ranking_never_lists_a_top_product_as_flop():
    # With fewer than 2 * n products, the flop list holds only those left after the top.
    df = pd.DataFrame({"product_id": ["A", "B", "C"], "amount": [300.0, 200.0, 100.0]})
    rank = product_ranking(df, n=2)
    assert list(rank["top"].index) == ["A", "B"]
    assert list(rank["flop"].index) == ["C"]
    assert product_ranking(df, n=3)["flop"].empty


def test_trend_is_growing(sales):
    trend = sales_trend(sales)
    assert trend.direction == "up"
    assert trend.yoy_growth_pct is not None and trend.yoy_growth_pct > 5


def test_trend_skips_partial_first_month():
    # Flat sales starting on Jan 20: January is partial and must not count as a weak
    # month, otherwise flat sales read as +26 % "up".
    days = pd.date_range("2024-01-20", "2024-07-31", freq="D")
    trend = sales_trend(pd.DataFrame({"date": days, "amount": 100.0}))
    assert trend.monthly.index[0] == pd.Timestamp("2024-02-01")
    assert trend.last_3m_growth_pct is not None and abs(trend.last_3m_growth_pct) < 3
    assert trend.direction == "flat"


def test_trend_abstains_when_partial_first_month_leaves_too_few_months():
    # Jan 20 -> Jun 30 holds only 5 complete months: no 3-month comparison is possible.
    days = pd.date_range("2024-01-20", "2024-06-30", freq="D")
    trend = sales_trend(pd.DataFrame({"date": days, "amount": 100.0}))
    assert len(trend.monthly) == 5
    assert trend.last_3m_growth_pct is None
    assert trend.direction == "flat"


def test_trend_keeps_first_month_starting_on_the_first():
    days = pd.date_range("2024-01-01", "2024-06-30", freq="D")
    trend = sales_trend(pd.DataFrame({"date": days, "amount": 100.0}))
    assert len(trend.monthly) == 6
    assert trend.last_3m_growth_pct is not None


def test_detects_generated_seasonality(sales):
    seas = detect_seasonality(sales)
    assert seas.has_yearly_seasonality
    assert seas.peak_month in {"Nov", "Dec", "Jan"}
    assert seas.trough_month in {"Jun", "Jul", "Aug", "Sep"}
    assert seas.peak_weekday == "Sat"
    assert seas.monthly_index["Dec"] > seas.monthly_index["Aug"]


def test_no_seasonality_on_flat_data():
    dates = pd.date_range("2023-01-01", "2024-12-31", freq="D")
    flat = pd.DataFrame({"date": dates.strftime("%Y-%m-%d"), "amount": 100.0})
    assert not detect_seasonality(flat).has_yearly_seasonality


def test_product_names_from_catalog():
    catalog = pd.DataFrame({"product_id": ["P1", "P2"], "name": ["Rice", None]})
    assert product_names(catalog) == {"P1": "Rice"}
    assert product_names(pd.DataFrame({"product_id": ["P1"]})) == {}


def test_product_ranking_adds_names(sales):
    rank = product_ranking(sales, n=2, names={"P001": "Rice 25kg"})
    assert list(rank["top"].columns) == ["name", "revenue", "share_pct"]
    assert rank["top"].loc["P001", "name"] == "Rice 25kg"
    assert rank["flop"].loc["P009", "name"] == ""
    assert "name" not in product_ranking(sales, n=2)["top"].columns
