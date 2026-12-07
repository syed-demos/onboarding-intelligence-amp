"""Coordinates for the server-rendered SVG charts. The markup is in templates/_charts.html."""


def trend(days: list, width: int = 720, height: int = 220) -> dict:
    """The daily trend: a bar per day for applications, a line for accounts opened."""
    left, bottom, top = 36, 24, 10
    plot_w, plot_h = width - left - 8, height - bottom - top
    peak = max([d["applications"] for d in days] + [1])
    step = 10 ** max(len(str(peak)) - 1, 0)
    ceiling = -(-peak // step) * step
    if ceiling // step < 3:
        step = max(step // 2, 1)
    slot = plot_w / max(len(days), 1)
    every = max(1, round(len(days) / 6))

    def y(value: int) -> float:
        return round(top + plot_h - value * plot_h / ceiling, 1)

    bars, points, labels = [], [], []
    for i, day in enumerate(days):
        x = left + i * slot
        bars.append({"x": round(x + slot * 0.18, 1), "y": y(day["applications"]), "w": round(slot * 0.64, 1),
                     "h": round(top + plot_h - y(day["applications"]), 1), **day})
        points.append(f"{round(x + slot / 2, 1)},{y(day['opened'])}")
        if i % every == 0 or i == len(days) - 1:
            labels.append({"x": round(x + slot / 2, 1), "text": day["day"][5:]})
    ticks = [{"y": y(v), "value": v} for v in range(0, ceiling + 1, step)]
    return {"width": width, "height": height, "left": left, "right": width - 8, "bottom": top + plot_h,
            "bars": bars, "line": " ".join(points), "labels": labels, "ticks": ticks,
            "first": days[0]["day"] if days else "", "last": days[-1]["day"] if days else ""}
