"""Weekly report: KPIs, forecasts, alerts and 3 priority actions (Markdown/HTML)."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime

import pandas as pd

from mide.agent.decision import (
    BusinessData,
    Finding,
    fact_label,
    fact_sep,
    fact_value,
    list_sep,
    run_modules,
)
from mide.utils.french import french_date

_ACTION_LIMIT = 3
STALE_AFTER_DAYS = 30  # older sales data gets a warning at the top of the alerts
RECENT_ANOMALY_DAYS = 90  # anomalies ending earlier than this before the last sale are summarized
_ANOMALY_END = re.compile(r" (?:on|from) (\d{4}-\d{2}-\d{2})(?: (?:->|to) (\d{4}-\d{2}-\d{2}))?:")

_T = {
    "fr": {"title": "Rapport hebdomadaire MIDE", "kpis": "Indicateurs clés", "forecast": "Prévisions",
           "alerts": "Alertes", "actions": "Actions prioritaires", "none": "Aucune",
           "nodata": "Aucune donnée de ventes ou de marketing exploitable.",
           "generated": "Généré le"},
    "en": {"title": "MIDE weekly report", "kpis": "Key indicators", "forecast": "Forecasts",
           "alerts": "Alerts", "actions": "Priority actions", "none": "None",
           "nodata": "No usable sales or marketing data.",
           "generated": "Generated on"},
}

# Display labels of the business fact keys; the keys stay English for the agent facts.
@dataclass
class Action:
    """A prioritized recommendation with the figures that justify it.

    ``impact`` is the amount of revenue at stake (None when the action has no
    monetary figure); ``basis`` says what kind of figure it is: "observed" (past
    revenue), "calculated" (gap to the expected level) or "estimate" (upper bound).
    """

    text: str
    evidence: str
    impact: float | None = None
    basis: str = ""

    def priority(self, language: str) -> str:
        """Why the action has its rank, e.g. 'amount at stake: 285,353 (estimate, upper bound)'."""
        if self.impact is None:
            return ""
        lang = language if language in _BASIS else "fr"
        label, kinds = _BASIS[lang]
        kind = f" ({kinds[self.basis]})" if self.basis in kinds else ""
        return f"{label}{fact_sep(lang)}{fact_value(f'{self.impact:,.0f}', lang)}{kind}"


# How each action figure was obtained, so an estimate is never read as a sure gain.
_BASIS = {
    "fr": ("montant en jeu", {"observed": "chiffre d'affaires passé",
                              "calculated": "écart à la normale",
                              "estimate": "estimation, borne haute"}),
    "en": ("amount at stake", {"observed": "past revenue",
                               "calculated": "gap to expected",
                               "estimate": "estimate, upper bound"}),
}


@dataclass
class Report:
    """Sections of the weekly report (all derived from the data, no LLM)."""

    language: str
    generated: date
    kpis: dict[str, str] = field(default_factory=dict)
    forecasts: dict[str, str] = field(default_factory=dict)
    alerts: list[str] = field(default_factory=list)
    actions: list[Action] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not (self.kpis or self.forecasts or self.alerts or self.actions)


def _by_module(findings: list[Finding]) -> dict[str, Finding]:
    return {f.module: f for f in findings}


def _join_names(names: list[str], fr: bool) -> str:
    """Join names as a sentence would: "A", "A and B", "A, B and C" ("et" in French)."""
    if len(names) < 2:
        return "".join(names)
    return f"{', '.join(names[:-1])} {'et' if fr else 'and'} {names[-1]}"


_CHANNEL_ROI = re.compile(r"^ROI (\S+?),")


def underperforming_with_roi(facts: dict[str, str]) -> str:
    """Underperforming channels with the ROI that flags them: "Radio (ROI -0.18), SMS (ROI -0.58)".

    The ROI comes from the "channel X" fact; a channel without one is listed by name only.
    """
    out = []
    for name in facts.get("underperforming", "").split(", "):
        m = _CHANNEL_ROI.match(facts.get(f"channel {name}", ""))
        out.append(f"{name} (ROI {m.group(1)})" if m else name)
    return ", ".join(out)


def rank_actions(actions: list[Action]) -> list[Action]:
    """Order actions by amount at stake, largest first.

    Actions without a monetary figure come after the quantified ones, in their
    original order (a fixed order is not evidence, so it only breaks ties).
    """
    quantified = sorted((a for a in actions if a.impact is not None),
                        key=lambda a: -(a.impact or 0.0))
    return quantified + [a for a in actions if a.impact is None]


def _actions(f: dict[str, Finding], fr: bool, last_day: date | None = None) -> list[Action]:
    """Candidate actions (churn, marketing budget, anomaly, sales trend), ranked by impact.

    The anomaly action is only proposed for an anomaly in the recent window (see
    recent_anomaly_alerts), so it never asks to investigate an event the alerts left out.
    A churn action with no customer at high risk is not proposed: nothing to act on.
    """
    out: list[Action] = []

    lang = "fr" if fr else "en"

    def label(key: str) -> str:
        return fact_label(key, lang)

    def val(value: str) -> str:
        return fact_value(value, lang)

    sep, ls = fact_sep(lang), list_sep(lang)

    cust = f.get("customers")
    if cust and "churn" in cust.facts and cust.metrics.get("churn customers", 1) > 0:
        out.append(Action(
            "Relancer les clients à risque de départ" if fr else "Re-engage customers at churn risk",
            f"{label('churn')}{sep}{val(cust.facts['churn'])}",
            cust.metrics.get("churn"), "observed"))
    mkt = f.get("marketing")
    if mkt:
        # The budget action rests on ROAS: carry the attribution caveat with it.
        check = mkt.facts.get("attribution check")
        caveat = f"{ls}{label('attribution check')}{sep}{val(check)}" if check else ""
        moves = [(k, v) for k, v in mkt.facts.items() if k.startswith("move ")]
        if moves:
            # Cite every suggested move: the alerts list all underperforming channels,
            # so the action must not silently drop all but the first one. With several
            # moves, keep the "move X" label: "Radio: 6,840 to Email" alone does not
            # say which way the budget goes.
            sources = _join_names([k[5:] for k, _ in moves], fr)
            detail = (val(moves[0][1]) if len(moves) == 1
                      else ls.join(f"{label(k)}{sep}{val(v)}" for k, v in moves))
            gains = [mkt.metrics[k] for k, _ in moves if k in mkt.metrics]
            out.append(Action(
                (f"Réallouer le budget depuis {sources}" if fr
                 else f"Reallocate budget from {sources}"),
                f"{detail}{ls}{label('best channel')}{sep}{val(mkt.facts.get('best channel', '-'))}{caveat}",
                sum(gains) if len(gains) == len(moves) else None, "estimate"))
        elif "best channel" in mkt.facts:
            out.append(Action(
                "Renforcer le canal le plus rentable" if fr else "Invest more in the best channel",
                f"{label('best channel')}{sep}{val(mkt.facts['best channel'])}{caveat}"))
    ins = f.get("insights")
    anomalies = [(k, v) for k, v in ins.facts.items() if k.startswith("anomaly ")] if ins else []
    anomalies = [(k, v) for k, v in anomalies if _is_recent(v, last_day)]
    if anomalies and ins:  # chronological order: the last one is the most recent
        key, latest = anomalies[-1]
        out.append(Action(
            "Analyser la cause de l'anomalie de ventes la plus récente" if fr
            else "Investigate the cause of the latest sales anomaly",
            val(latest), ins.metrics.get(key), "calculated"))
    sal = f.get("sales")
    if sal and "trend" in sal.facts:
        # Stock is bought for the coming weeks: cite the 30d forecast next to the past trend,
        # since a rising trend can come with a lower forecast (e.g. after a seasonal peak).
        forecast = sal.facts.get("forecast 30d")
        outlook = f"{ls}{label('forecast 30d')}{sep}{val(forecast)}" if forecast else ""
        out.append(Action(
            "Surveiller la tendance des ventes et ajuster les stocks" if fr
            else "Track the sales trend and adjust stock",
            f"{label('trend')}{sep}{val(sal.facts['trend'])}{outlook}"))
    return rank_actions(out)[:_ACTION_LIMIT]


def _last_sale_day(data: BusinessData) -> date | None:
    """Latest valid date in the sales table, or None if there is none."""
    if data.sales is None or "date" not in data.sales.columns:
        return None
    last = pd.to_datetime(data.sales["date"], errors="coerce").max()
    return None if pd.isna(last) else last.date()


def stale_data_alert(data: BusinessData, today: date, fr: bool) -> str | None:
    """Warn when the latest sale is more than STALE_AFTER_DAYS before the report date."""
    last = _last_sale_day(data)
    if last is None:
        return None
    age = (today - last).days
    if age <= STALE_AFTER_DAYS:
        return None
    if fr:
        return (f"données anciennes\u00a0: dernière vente le {french_date(last)}, {age} jours avant ce "
                "rapport\u00a0; les chiffres décrivent cette période, pas aujourd'hui")
    return (f"stale data: last sale on {last.isoformat()}, {age} days before this report; "
            "figures describe that period, not today")


def _anomaly_end(text: str) -> date | None:
    """Last day of an anomaly from its description ("drop from A to B: ..." or "drop on A: ..."), or None."""
    m = _ANOMALY_END.search(text)
    if not m:
        return None
    try:
        return date.fromisoformat(m.group(2) or m.group(1))
    except ValueError:
        return None


def _recent_cutoff(last_day: date) -> date:
    return date.fromordinal(last_day.toordinal() - RECENT_ANOMALY_DAYS)


def _is_recent(anomaly: str, last_day: date | None) -> bool:
    """True if the anomaly ends within RECENT_ANOMALY_DAYS of last_day (or cannot be dated)."""
    if last_day is None:
        return True
    end = _anomaly_end(anomaly)
    return end is None or end >= _recent_cutoff(last_day)


def recent_anomaly_alerts(anomalies: list[str], last_day: date | None, fr: bool) -> list[str]:
    """Keep anomalies that end within RECENT_ANOMALY_DAYS of the last sale; count the others.

    The cutoff is relative to the last data day, not the report date: the stale-data alert
    already says when the data is old, and every anomaly would be "old" otherwise.
    """
    if last_day is None:
        return anomalies
    cutoff = _recent_cutoff(last_day)
    recent = [a for a in anomalies if _is_recent(a, last_day)]
    older = len(anomalies) - len(recent)
    if older and not recent:
        # "older" needs something to be older than: say first that nothing is recent.
        return [f"aucune anomalie depuis le {french_date(cutoff)} ({older} plus "
                f"ancienne{'' if older == 1 else 's'} non listée{'' if older == 1 else 's'})"
                if fr else f"no anomaly since {cutoff.isoformat()} ({older} older "
                f"one{'' if older == 1 else 's'} not listed)"]
    if older:
        recent.append(
            f"{older} anomalie{'' if older == 1 else 's'} plus ancienne{'' if older == 1 else 's'} "
            f"(avant le {french_date(cutoff)}) non listée{'' if older == 1 else 's'}"
            if fr else f"{older} older anomal{'y' if older == 1 else 'ies'} "
            f"(before {cutoff.isoformat()}) not listed")
    return recent


def build_report(data: BusinessData, language: str = "fr", today: date | None = None) -> Report:
    """Build the report from the business tables (missing tables are skipped)."""
    lang = language if language in _T else "fr"
    findings = _by_module(run_modules(["insights", "sales", "customers", "marketing"], data))
    report = Report(lang, today or datetime.now(UTC).date())
    if "insights" in findings:
        report.kpis = {k: v for k, v in findings["insights"].facts.items()
                       if not k.startswith("anomaly")}
        report.alerts = [fact_value(a, lang) for a in recent_anomaly_alerts(
            [v for k, v in findings["insights"].facts.items() if k.startswith("anomaly")],
            _last_sale_day(data), lang == "fr")]
    if "sales" in findings:
        report.forecasts = {k: v for k, v in findings["sales"].facts.items()
                            if k.startswith("forecast")}
    if "customers" in findings and "churn" in findings["customers"].facts:
        report.alerts.append(
            f"{fact_label('churn', lang)}{fact_sep(lang)}{fact_value(findings['customers'].facts['churn'], lang)}")
    if "marketing" in findings and findings["marketing"].facts.get("underperforming", "none") != "none":
        report.alerts.append(
            f"{fact_label('underperforming', lang)}{fact_sep(lang)}"
            f"{fact_value(underperforming_with_roi(findings['marketing'].facts), lang)}")
    report.actions = _actions(findings, lang == "fr", _last_sale_day(data))
    stale = stale_data_alert(data, report.generated, lang == "fr")
    if stale and not report.empty:
        report.alerts.insert(0, stale)
    return report


def _report_day(report: Report) -> str:
    """Report date: long form in French ("20 novembre 2026"), ISO in English."""
    return french_date(report.generated) if report.language == "fr" else report.generated.isoformat()


def render_markdown(report: Report) -> str:
    t = _T[report.language]
    lines = [f"# {t['title']}", "", f"_{t['generated']} {_report_day(report)}_", ""]
    if report.empty:
        return "\n".join(lines + [t["nodata"], ""])
    def items(facts: dict[str, str]) -> list[str]:
        return [f"- **{fact_label(k, report.language)}**{fact_sep(report.language)}{fact_value(v, report.language)}"
                for k, v in facts.items()]

    lines += [f"## {t['kpis']}", ""] + items(report.kpis)
    lines += ["", f"## {t['forecast']}", ""] + items(report.forecasts)
    lines += ["", f"## {t['alerts']}", ""] + ([f"- {a}" for a in report.alerts] or [t["none"]])
    lines += ["", f"## {t['actions']}", ""]
    for i, a in enumerate(report.actions, start=1):
        why = a.priority(report.language)
        lines.append(f"{i}. **{a.text}** — {a.evidence}" + (f" — _{why}_" if why else ""))
    return "\n".join(lines) + "\n"


# Phones zoom out pages without a viewport tag, so the report would be unreadable there.
# The style is inline: the report stays a single offline file (no network, no assets).
_HTML_VIEWPORT = '<meta name="viewport" content="width=device-width, initial-scale=1">'
_HTML_STYLE = ("body{font-family:system-ui,sans-serif;line-height:150%;max-width:48rem;"
               "margin:0 auto;padding:1rem;overflow-wrap:anywhere}")


def render_html(report: Report) -> str:
    t = _T[report.language]
    e = html.escape

    def ul(items: list[str], tag: str = "ul") -> str:
        body = "".join(f"<li>{i}</li>" for i in items) or f"<li>{e(t['none'])}</li>"
        return f"<{tag}>{body}</{tag}>"

    body = [f"<h1>{e(t['title'])}</h1>", f"<p><em>{e(t['generated'])} {e(_report_day(report))}</em></p>"]
    if report.empty:
        body.append(f"<p>{e(t['nodata'])}</p>")
    else:
        def facts(items: dict[str, str]) -> str:
            lang = report.language
            return ul([f"<b>{e(fact_label(k, lang))}</b>{fact_sep(lang)}{e(fact_value(v, lang))}"
                       for k, v in items.items()])

        body += [
            f"<h2>{e(t['kpis'])}</h2>", facts(report.kpis),
            f"<h2>{e(t['forecast'])}</h2>", facts(report.forecasts),
            f"<h2>{e(t['alerts'])}</h2>", ul([e(a) for a in report.alerts]),
            f"<h2>{e(t['actions'])}</h2>",
            ul([f"<b>{e(a.text)}</b> — {e(a.evidence)}"
                + (f" — <em>{e(a.priority(report.language))}</em>" if a.impact is not None else "")
                for a in report.actions], "ol"),
        ]
    return (f"<!doctype html><html lang=\"{report.language}\"><head><meta charset=\"utf-8\">"
            f"{_HTML_VIEWPORT}<style>{_HTML_STYLE}</style>"
            f"<title>{e(t['title'])}</title></head><body>{''.join(body)}</body></html>\n")
