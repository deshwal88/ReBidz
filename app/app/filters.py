"""Template helpers: money, time left, placeholders."""
from datetime import datetime, timezone

from flask import url_for


def register_filters(app):
    @app.template_filter("money")
    def money(cents):
        return "—" if cents is None else f"${cents / 100:,.2f}"

    @app.template_filter("timeleft")
    def timeleft(end_at):
        secs = int((end_at - datetime.now(timezone.utc)).total_seconds())
        if secs <= 0: return "ended"
        d, rem = divmod(secs, 86400); h, rem = divmod(rem, 3600); m, s = divmod(rem, 60)
        return f"{d}d {h}h" if d else f"{h}h {m}m" if h else f"{m}m {s}s"

    @app.template_filter("ending_soon")
    def ending_soon(end_at):
        return (end_at - datetime.now(timezone.utc)).total_seconds() < 1800

    @app.template_filter("local")
    def local(ts, fmt="%b %d, %I:%M %p"):
        from zoneinfo import ZoneInfo
        return "—" if ts is None else ts.astimezone(ZoneInfo("America/New_York")).strftime(fmt)

    @app.template_global()
    def server_now():
        """The server's current time, so page countdowns follow the server clock, not the visitor's."""
        return datetime.now(timezone.utc).isoformat()

    @app.template_global()
    def photo(item):
        """The item's photo, or the grey placeholder when it has none."""
        url = item.get("photo_url")
        return url if url else url_for("static", filename="placeholder.svg")
