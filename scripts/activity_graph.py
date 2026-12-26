#!/usr/bin/env python3
"""Draw the last 31 days of public GitHub contributions as an SVG.

Usage: GITHUB_TOKEN=... python activity_graph.py USER OUTPUT.svg
"""
import datetime
import json
import os
import sys
import urllib.request

QUERY = """query($user: String!, $from: DateTime!, $to: DateTime!) {
  user(login: $user) { contributionsCollection(from: $from, to: $to) {
    contributionCalendar { weeks { contributionDays { date contributionCount } } } } } }"""


def fetch(user):
    now = datetime.datetime.now(datetime.timezone.utc)
    variables = {"user": user, "from": (now - datetime.timedelta(days=30)).strftime("%Y-%m-%dT00:00:00Z"), "to": now.strftime("%Y-%m-%dT%H:%M:%SZ")}
    request = urllib.request.Request("https://api.github.com/graphql", data=json.dumps({"query": QUERY, "variables": variables}).encode(),
                                     headers={"Authorization": "Bearer " + os.environ["GITHUB_TOKEN"], "User-Agent": user})
    with urllib.request.urlopen(request, timeout=30) as response:
        answer = json.load(response)
    if answer.get("errors"):
        sys.exit("GitHub answered: %s" % answer["errors"])
    weeks = answer["data"]["user"]["contributionsCollection"]["contributionCalendar"]["weeks"]
    return [(d["date"], d["contributionCount"]) for w in weeks for d in w["contributionDays"]]


def draw(days, title):
    left, top, width, height = 60, 70, 1100, 230
    step = max(1, -(-max(count for _, count in days) // 4))
    peak = step * 4
    points = [(left + width * i / max(1, len(days) - 1), top + height * (1 - count / peak)) for i, (_, count) in enumerate(days)]
    line = " ".join("%.1f,%.1f" % p for p in points)
    out = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1200 360" role="img" aria-label="%s">' % title,
           '<style>text{font-family:"Segoe UI",Helvetica,Arial,sans-serif;fill:#00F7FF}.t{font-size:22px;font-weight:600}.a{font-size:13px}</style>',
           '<defs><linearGradient id="f" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#00F7FF" stop-opacity=".45"/>'
           '<stop offset="1" stop-color="#00F7FF" stop-opacity=".03"/></linearGradient></defs>',
           '<rect width="1200" height="360" rx="10" fill="#0D1117"/>', '<text x="600" y="38" class="t" text-anchor="middle">%s</text>' % title]
    for i in range(5):
        y = top + height * i / 4
        out.append('<path d="M%d %.1fh%d" stroke="#30363D" stroke-dasharray="3 5"/>' % (left, y, width))
        out.append('<text x="%d" y="%.1f" class="a" text-anchor="end">%d</text>' % (left - 12, y + 4, peak - step * i))
    out.append('<polygon points="%d,%d %s %d,%d" fill="url(#f)"/>' % (left, top + height, line, left + width, top + height))
    out.append('<polyline points="%s" fill="none" stroke="#FF00FF" stroke-width="3" stroke-linejoin="round"/>' % line)
    for i, ((x, y), (date, count)) in enumerate(zip(points, days)):
        out.append('<circle cx="%.1f" cy="%.1f" r="4" fill="#FFF"><title>%s: %d</title></circle>' % (x, y, date, count))
        if (len(days) - 1 - i) % 3 == 0:
            day = datetime.date.fromisoformat(date)
            out.append('<text x="%.1f" y="%d" class="a" text-anchor="middle">%s</text>' % (x, top + height + 28, day.strftime("%d %b")))
    return "\n".join(out + ["</svg>", ""])


if __name__ == "__main__":
    user, output = sys.argv[1:3]
    svg = draw(fetch(user), "MD MAHFUJ \u2014 Contributions, last 31 days")
    os.makedirs(os.path.dirname(output) or ".", exist_ok=True)
    with open(output, "w", encoding="utf-8") as f:
        f.write(svg)
