"""تحليل موظفي وشركات War Era من الواجهة الرسمية api2.warera.io (قراءة فقط)."""
import asyncio
from statistics import median

import aiohttp

BASE = "https://api2.warera.io/trpc/"


class ApiError(Exception):
    def __init__(self, status: int, path: str, detail: str = ""):
        super().__init__(f"{path}: HTTP {status} {detail}")
        self.status = status
        self.path = path
        self.detail = detail


def clean_key(raw: str) -> str:
    """يزيل الأخطاء الشائعة عند اللصق: مسافات، تنصيص، اسم المتغير."""
    key = raw.strip().strip("\"'").strip()
    if key.startswith("WARERA_API_KEY="):
        key = key.split("=", 1)[1].strip().strip("\"'")
    return key


def describe_key(key: str) -> str:
    """وصف لا يكشف المفتاح."""
    return f"طوله {len(key)}، يبدأ بـ wae_: {'نعم' if key.startswith('wae_') else 'لا'}"


async def call(session, path: str, payload: dict | None = None):
    async with session.post(BASE + path, json=payload or {}) as response:
        if response.status != 200:
            body = await response.text()
            key = session.headers.get("x-api-key", "")
            if key:
                body = body.replace(key, "***")
            raise ApiError(response.status, path, body[:200])
        return (await response.json())["result"]["data"]


class PlayerNotFound(Exception):
    def __init__(self, suggestions: list):
        super().__init__("player not found")
        self.suggestions = suggestions


async def find_player(session, name: str) -> tuple[str, str]:
    """يرجع (رقم اللاعب، اسمه) عند تطابق الاسم تماماً."""
    ids = await call(session, "search.searchUsers", {"searchText": name})
    users = await asyncio.gather(*(call(session, "user.getUserLite", {"userId": i}) for i in ids[:10]))
    for user_id, user in zip(ids, users):
        if user["username"].casefold() == name.casefold():
            return user_id, user["username"]
    raise PlayerNotFound([u["username"] for u in users[:5]])


async def fetch(api_key: str, player: str | None):
    """يجلب (اسم اللاعب، الشركات، السعة، الموظفين، الأسعار، المنتجات)."""
    api_key = clean_key(api_key)
    timeout = aiohttp.ClientTimeout(total=45)
    async with aiohttp.ClientSession(headers={"x-api-key": api_key}, timeout=timeout) as session:
        prices, config = await asyncio.gather(
            call(session, "itemTrading.getPrices"),
            call(session, "gameConfig.getGameConfig"),
        )
        title = None
        if player:
            user_id, title = await find_player(session, player.strip())
        else:
            mine = await call(session, "employee.getMyEmployees")
            if not mine:
                return None, {}, {}, [], prices, config["items"]
            user_id = mine[0]["owner"]
        ids = (await call(session, "company.getCompanies", {"userId": user_id, "perPage": 20}))["items"]
        rosters = await asyncio.gather(
            *(call(session, "employee.getCompanyRoster", {"companyId": i}) for i in ids))
        companies = await asyncio.gather(*(call(session, "company.getById", {"companyId": i}) for i in ids))
    caps = {i: (r.get("hourly") or {}).get("cap") for i, r in zip(ids, rosters)}
    employees = [e for r in rosters for e in r["employees"]]
    return title, dict(zip(ids, companies)), caps, employees, prices, config["items"]


async def analyze(api_key: str, player: str | None = None) -> str:
    """بدون اسم: حساب صاحب المفتاح. مع اسم: شركات ذلك اللاعب."""
    title, companies, _, employees, prices, items = await fetch(api_key, player)
    if not companies:
        return "لا توجد شركات أو موظفون لتحليلهم."
    report = build_report(employees, companies, prices, items)
    return f"👤 {title}\n{report}" if title else report


async def improve(api_key: str, player: str | None = None, min_profit: float | None = None) -> str:
    title, companies, caps, employees, prices, items = await fetch(api_key, player)
    if not companies:
        return "لا توجد شركات أو موظفون لتحليلهم."
    plan = build_plan(employees, companies, caps, prices, items, min_profit)
    return f"👤 {title}\n{plan}" if title else plan


def is_away(e: dict) -> bool:
    return (e["estimate"]["production"] == 0
            or any(m.get("kind") == "away" for m in e.get("eventModifiers") or []))


def build_plan(employees: list, companies: dict, caps: dict, prices: dict, items: dict,
               min_profit: float | None = None) -> str:
    """خطة لكل شركة: من يُطرد ويُستبدل، من يُدرّب، وكم مكاناً فارغاً."""
    values = {cid: point_value(c["itemCode"], prices, items) for cid, c in companies.items()}

    def profit(e):
        return e["estimate"]["production"] * values[e["company"]] - e["wage"]

    priced = [e for e in employees if values.get(e["company"]) is not None and not is_away(e)]
    if min_profit is None:
        # الحد الافتراضي: 40% من وسيط ربح موظفيك
        limit = max(0.0, 0.4 * median(profit(e) for e in priced)) if priced else 0.0
    else:
        limit = min_profit

    lines = [f"حد الاستبدال: ربح أقل من {limit:.3f}/س مع انتهاء التدريب."]
    for cid, company in companies.items():
        value = values[cid]
        staff = [e for e in employees if e["company"] == cid]
        lines.append(f"\n🏭 {company['name']} ({company['itemCode']})")
        if value is None:
            lines.append("لا يوجد سعر لهذا المنتج، لا أستطيع التقييم.")
            continue
        if any(e.get("companyDisabled") for e in staff):
            lines.append("⚠️ الشركة معطلة، فعّلها أولاً.")
            continue

        replace, train, check, keep = [], [], [], []
        for e in staff:
            name, left = e["name"], e.get("potential", 0)
            if is_away(e):
                check.append(f"{name} (إنتاجه صفر، قد يكون غياباً مؤقتاً)")
            elif profit(e) < limit:
                if left > 0:
                    train.append(f"{name} (ضعيف، بقي له {left} تدريب)")
                else:
                    replace.append(f"{name} (ربح {profit(e):+.3f}/س ولا تدريب له)")
            elif left > 0:
                train.append(f"{name} (بقي له {left})")
            else:
                keep.append(name)
            if e.get("retireInDays", 999) <= 5:
                check.append(f"{name} (يطلب التقاعد قريباً، جهّز بديله)")
            if e["happinessBreakdown"]["value"] < 40:
                check.append(f"{name} (سعادته منخفضة)")

        free = max(0, (caps.get(cid) or len(staff)) - len(staff))
        if replace:
            lines.append("❌ اطرد وجيب جديد: " + "، ".join(replace))
        if train:
            lines.append("🎓 درّب: " + "، ".join(train))
        if check:
            lines.append("👀 انتبه: " + "، ".join(check))
        if keep:
            lines.append("✅ أبقِ: " + "، ".join(keep))
        if free:
            lines.append(f"➕ أماكن فارغة: {free}، وظّف فيها.")
        if replace or free:
            lines.append(f"عند الاختيار: /worker مع point_price = {value:.3f}")

    lines.append("\nالجديد يبدأ عادة أضعف من المدرَّب، فلا تطرد موظفاً رابحاً بلا داعٍ. "
                 "البوت ينصح فقط، والطرد والتوظيف تنفذه أنت في اللعبة.")
    return "\n".join(lines).strip()


def point_value(item_code: str, prices: dict, items: dict) -> float | None:
    """قيمة نقطة الإنتاج = (سعر المنتج - سعر المواد الخام) ÷ نقاط الإنتاج المطلوبة."""
    item = items.get(item_code) or {}
    price, points = prices.get(item_code), item.get("productionPoints")
    if price is None or not points:
        return None
    needs = item.get("productionNeeds") or {}
    if any(code not in prices for code in needs):
        return None
    return (price - sum(prices[code] * qty for code, qty in needs.items())) / points


def build_report(employees: list, companies: dict, prices: dict, items: dict) -> str:
    lines = []
    for company_id, company in companies.items():
        item_code = company["itemCode"]
        value = point_value(item_code, prices, items)
        staff = [e for e in employees if e["company"] == company_id]
        lines.append(f"\n🏭 {company['name']} ({item_code})")
        if not staff:
            lines.append("لا يوجد موظفون.")
            continue
        if value is None:
            lines.append("لا يوجد سعر لهذا المنتج، لا أستطيع حساب الربح.")
            continue
        if any(e.get("companyDisabled") for e in staff):
            lines.append("⚠️ الشركة معطلة والإنتاج صفر، فعّلها أولاً ثم أعد التحليل.")
            continue

        total = 0.0
        rows = []
        for e in staff:
            production, wage = e["estimate"]["production"], e["wage"]
            profit = production * value - wage
            total += profit
            rows.append((profit, e))
        for profit, e in sorted(rows, key=lambda r: r[0]):
            happiness = e["happinessBreakdown"]["value"]
            line = (f"• {e['name']}: إنتاج {e['estimate']['production']:.2f}/س، "
                    f"راتب {e['wage']:.3f}، ربح {profit:+.3f}/س، سعادة {happiness:.0f}")
            notes = []
            left = e.get("potential", 0)
            away = any(m.get("kind") == "away" for m in e.get("eventModifiers") or [])
            if away or e["estimate"]["production"] == 0:
                notes.append("⏸️ إنتاجه صفر الآن، قد يكون غياباً مؤقتاً، افحصه في اللعبة قبل طرده")
            elif profit < 0:
                if left > 0:
                    notes.append("❌ خاسر الآن، درّبه (تقليل راتب أو إنتاج) أو اطرده")
                else:
                    notes.append("❌ خاسر ولا يمكن تدريبه، الأفضل طرده")
            elif left > 0 and e.get("trainingsToday", 0) < e.get("trainingsPerDay", 1):
                notes.append("🎓 يمكن تدريبه اليوم")
            if happiness < 40:
                notes.append("😟 سعادته منخفضة وقد يترك العمل")
            lines.append(line + ("\n   " + "، ".join(notes) if notes else ""))
        lines.append(f"ربح الموظفين: {total:+.3f}/س (≈ {total * 24:+.2f} باليوم)")

    values = {code: point_value(code, prices, items) for code in items}
    top = sorted(((v, c) for c, v in values.items() if v is not None), reverse=True)[:3]
    if top:
        lines.append("\n📈 أربح المنتجات لكل نقطة إنتاج الآن: " + "، ".join(f"{c} ({v:.3f})" for v, c in top))
        lines.append("قبل تغيير منتج أي شركة احسب كلفة التغيير وخسارة خبرة التخصص.")

    lines.append("\nالحساب بأسعار السوق الحالية، قبل أجر المدير وأي ضريبة لا تشملها أرقام اللعبة. "
                 "البوت لا يطرد أحداً، القرار لك.")
    return "\n".join(lines).strip()
