"""Схема топології MongoDB: 4 сервери × (3 шарди + configRS), ролі реплік."""
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch

plt.rcParams["font.family"] = "DejaVu Sans"
servers = ["mongo-node-a\n(резервний)", "mongo-node-b", "mongo-node-c", "mongo-node-d"]
rows = [("shard1RS :27101", ["S", "P", "", "S"]),
        ("shard2RS :27102", ["S", "S", "P", ""]),
        ("shard3RS :27103", ["S", "", "S", "P"]),
        ("configRS :27019", ["", "C", "C", "C"])]
col = {"P": ("#c9eec4", "#2e7d32", "PRIMARY"), "S": ("#dbe9fb", "#3367d6", "SECONDARY"),
       "C": ("#eceff1", "#5b6770", "config")}

fig, ax = plt.subplots(figsize=(12, 7.2))
ax.set_xlim(0, 12); ax.set_ylim(0, 8.1); ax.axis("off")

def box(x, y, w, h, fc, ec, text, fs=10, bold=False, lw=1.3):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.02,rounding_size=0.12",
                                fc=fc, ec=ec, lw=lw))
    ax.text(x + w / 2, y + h / 2, text, ha="center", va="center", fontsize=fs,
            fontweight="bold" if bold else "normal")

# backend + routers
box(4.6, 7.35, 2.8, 0.6, "#e8f0fe", "#3367d6", "Backend (motor)\nmongodb://mongos-1,mongos-2", 9)
box(3.0, 6.35, 2.4, 0.55, "white", "#5b6770", "mongos-1 :27017", 9)
box(6.6, 6.35, 2.4, 0.55, "white", "#5b6770", "mongos-2 :27027", 9)
for x in (4.2, 7.8):
    ax.annotate("", xy=(x, 6.9), xytext=(6.0, 7.35), arrowprops=dict(arrowstyle="->", color="#5b6770"))
ax.text(6.0, 6.08, "маршрутизація за хешем show_id → чанк → шарда (метадані в configRS)",
        ha="center", fontsize=9, color="#5b6770", style="italic")

x0, cw, y0, rh = 2.6, 2.3, 0.9, 1.0
for j, s in enumerate(servers):
    x = x0 + j * cw
    ax.add_patch(FancyBboxPatch((x + 0.05, y0 - 0.15), cw - 0.1, rh * 4 + 0.95,
                                boxstyle="round,pad=0.02,rounding_size=0.15", fc="#fafafa", ec="#9aa5ad", lw=1.2))
    ax.text(x + cw / 2, y0 + rh * 4 + 0.45, "Сервер " + "ABCD"[j] + "\n" + s, ha="center", va="center",
            fontsize=9.5, fontweight="bold")
for i, (name, roles) in enumerate(rows):
    y = y0 + (3 - i) * rh
    ax.text(x0 - 0.15, y + rh / 2 - 0.05, name, ha="right", va="center", fontsize=10, fontweight="bold")
    for j, r in enumerate(roles):
        if not r:
            continue
        fc, ec, label = col[r]
        box(x0 + j * cw + 0.25, y + 0.12, cw - 0.5, rh - 0.3, fc, ec, label, 9.5, bold=(r == "P"),
            lw=2 if r == "P" else 1.2)

ax.text(6.0, 0.25,
        "Кожна шарда — replica set із 3 членів на 3 різних серверах. Вимкнення БУДЬ-ЯКОГО одного сервера → "
        "кожна шарда\nвтрачає ≤ 1 з 3 реплік, більшість (2/3) зберігається → вибори нового PRIMARY за ~10 с, запис продовжується.",
        ha="center", va="center", fontsize=9, color="#333333")
fig.savefig(str(__import__("pathlib").Path(__file__).resolve().parents[1] / "figures" / "diag_topology.png"), dpi=170,
            bbox_inches="tight", facecolor="white")
