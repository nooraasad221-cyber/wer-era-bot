"""تحليل موظفي وشركات War Era من الواجهة الرسمية api2.warera.io (قراءة فقط)."""
import asyncio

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


async def analyze(api_key: str) -> str:
    api_key = clean_key(api_key)
    timeout = aiohttp.ClientTimeout(total=30)
    async with aiohttp.ClientSession(headers={"x-api-key": api_key}, timeout=timeout) as session:
        employees, prices, config = await asyncio.gather(
            call(session, "employee.getMyEmployees"),
            call(session, "itemTrading.getPrices"),
            call(session, "gameConfig.getGameConfig"),
        )
        if not employees:
            return "لا يوجد موظفون في هذا الحساب."
        ids = list({e["company"] for e in employees})
        companies = await asyncio.gather(*(call(session, "company.getById", {"companyId": i}) for i in ids))
    return build_report(employees, dict(zip(ids, companies)), prices, config["items"])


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
            if profit < 0:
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
