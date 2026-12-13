import random
from datetime import datetime, timedelta
from pathlib import Path
import pandas as pd

OUT_DIR = Path(__file__).resolve().parent


def generate():
    random.seed(42)
    regions = ["North", "South", "East", "West"]
    categories = ["Enterprise SaaS", "Cloud Infra", "Analytics Add-on", "Managed Services"]
    products = {
        "Enterprise SaaS": ["Core Platform", "Enterprise Suite"],
        "Cloud Infra": ["Compute Node", "Storage Vault"],
        "Analytics Add-on": ["BI Connector", "AI Copilot"],
        "Managed Services": ["24x7 Support", "Onboarding Pack"],
    }
    channels = ["Direct", "Partner", "Self-Serve"]

    # 1. Customers table
    customers = []
    for i in range(1, 61):
        customers.append(
            {
                "customer_id": f"CUST-{i:03d}",
                "customer_segment": random.choice(["Enterprise", "Mid-Market", "SMB"]),
                "region": random.choice(regions),
                "churn_risk": "Yes" if i % 7 == 0 else "No",
            }
        )
    cust_df = pd.DataFrame(customers)

    # 2. Sales_Orders (14 months: 2025-10 to 2026-11)
    sales_rows = []
    start = datetime(2025, 10, 1)
    oid = 1000
    for m_offset in range(14):
        month_dt = (start + timedelta(days=31 * m_offset)).replace(day=1)
        ym = month_dt.strftime("%Y-%m")
        # Seasonal boost in Nov/Dec, sharp drop in West in latest month (2026-11)
        season_mult = 1.22 if month_dt.month in (11, 12) else (0.92 if month_dt.month in (1, 2) else 1.0)
        for _ in range(38):
            oid += 1
            cust = random.choice(customers)
            reg = cust["region"]
            cat = random.choice(categories)
            prod = random.choice(products[cat])
            qty = random.randint(1, 8)
            unit_price = {"Enterprise SaaS": 1200, "Cloud Infra": 850, "Analytics Add-on": 600, "Managed Services": 950}[cat]
            rev = qty * unit_price * season_mult * random.uniform(0.85, 1.15)
            # Inject realistic drop in latest month (m_offset == 13) especially in West
            if m_offset == 13:
                rev *= 0.45 if reg == "West" else 0.85
            cost = rev * random.uniform(0.42, 0.58)
            sales_rows.append(
                {
                    "order_id": f"ORD-{oid}",
                    "order_date": (month_dt + timedelta(days=random.randint(0, 27))).strftime("%Y-%m-%d"),
                    "customer_id": cust["customer_id"],
                    "region": reg,
                    "category": cat,
                    "product": prod,
                    "channel": random.choice(channels),
                    "quantity": qty,
                    "revenue": round(rev, 2),
                    "cost": round(cost, 2),
                    "profit": round(rev - cost, 2),
                }
            )
    # Add 2 intentional duplicates & 2 nulls for data quality profiling
    sales_rows.append(dict(sales_rows[0]))
    sales_rows[5]["channel"] = None
    sales_df = pd.DataFrame(sales_rows)

    # 3. Operations_Backlog
    ops_rows = []
    for t_id in range(1, 181):
        m_off = random.randint(0, 13)
        dt = (start + timedelta(days=31 * m_off)).replace(day=1) + timedelta(days=random.randint(0, 27))
        status = random.choices(["Resolved", "Closed", "Open", "Pending", "Backlog"], weights=[45, 25, 12, 10, 8])[0]
        if m_off == 13:
            status = random.choices(["Resolved", "Open", "Pending", "Backlog"], weights=[25, 25, 25, 25])[0]
        ops_rows.append(
            {
                "ticket_id": f"TKT-{t_id:04d}",
                "created_at": dt.strftime("%Y-%m-%d"),
                "region": random.choice(regions),
                "business_unit": random.choice(["Support", "Onboarding", "Billing", "Infra"]),
                "status": status,
                "processing_time": round(random.uniform(2.0, 28.0) * (1.6 if m_off == 13 else 1.0), 2),
            }
        )
    ops_df = pd.DataFrame(ops_rows)

    xlsx_path = OUT_DIR / "enterprise_business_data.xlsx"
    with pd.ExcelWriter(xlsx_path, engine="openpyxl") as writer:
        sales_df.to_excel(writer, sheet_name="Sales_Orders", index=False)
        ops_df.to_excel(writer, sheet_name="Operations_Backlog", index=False)
        cust_df.to_excel(writer, sheet_name="Customers", index=False)

    csv_path = OUT_DIR / "sales_orders_sample.csv"
    sales_df.to_csv(csv_path, index=False)
    print(f"Generated {xlsx_path} and {csv_path}")


if __name__ == "__main__":
    generate()
