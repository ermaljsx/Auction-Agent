"""Generate fictional lots for the local design preview. No account, crawl or API."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


def snapshot(now):
    today = now.astimezone(ZoneInfo("Europe/Paris")).date()
    monday = today + timedelta(days=7 - today.weekday())
    sale = dict(room="Beauvais", house="alcopa", date=monday.isoformat(), state="upcoming", category="VP",
                fee_model=dict(rate=0.144, min=360, vat_rate=0.2, venue="room"))
    # Demo prices, names, report findings and scores are invented for layout tests.
    cars = [
        (214, "Toyota Corolla", "1.8 Hybrid 122h Dynamic", 2021, 68400, "Hybride", "Automatique", 10900, 91),
        (87, "Renault Clio V", "TCe 90 Intens", 2022, 41200, "Essence", "Manuelle", 7100, 88),
        (352, "Volkswagen Golf", "2.0 TDI 150 DSG7 Life", 2020, 82900, "Diesel", "Automatique", 12200, 86),
        (92, "Hyundai Kona", "Electric 64 kWh Creative", 2020, 75300, "Électrique", "Automatique", 8900, 84),
        (174, "Dacia Sandero", "Stepway TCe 90 Confort", 2021, 57400, "Essence", "Manuelle", 6500, 82),
        (113, "Mazda CX-30", "2.0 Skyactiv-G 122 Style", 2020, 91500, "Essence", "Manuelle", 12300, 81),
        (43, "Audi A3", "Sportback 35 TFSI", 2019, 114600, "Essence", "Manuelle", 13600, 79),
        (186, "BMW Série 3", "320d Touring", 2020, 126700, "Diesel", "Automatique", 16800, 77),
        (115, "Renault Captur", "TCe 140 EDC", 2021, 123000, "Essence", "Automatique", 11900, 74),
        (71, "Kia Ceed", "1.0 T-GDi", 2019, 109400, "Essence", "Manuelle", 8950, 72),
        (106, "Škoda Fabia", "1.0 TSI", 2019, 117300, "Essence", "Manuelle", 6600, 69),
        (322, "Citroën C3", "1.6 HDi", 2015, 151200, "Diesel", "Manuelle", 3600, 48),
        (123, "Peugeot 508", "2.0 HDi", 2016, 201300, "Diesel", "Automatique", 5800, 37),
        (211, "Fiat 500", "1.2 Lounge", 2016, 138500, "Essence", "Manuelle", 4800, 56),
        (90, "Opel Corsa", "1.4", 2014, 185000, "Essence", "Manuelle", 2800, 45),
    ]
    rows = []
    for i, (lot, name, trim, year, km, fuel, gearbox, start, score) in enumerate(cars):
        fees = round(start * 0.144, 2)
        total = start + fees
        defects = [] if i % 3 == 0 else [
            dict(severity="minor", system="Visibilité", code="3.2.1.a.1", label="Pare-brise légèrement endommagé")]
        car = dict(lot=lot, title=name, year=year, mileage=km, fuel=fuel, gearbox=gearbox,
                   tier="green" if score >= 80 else "yellow" if score >= 60 else "red",
                   score=score, effective_price=total, ct_result="FAVORABLE")
        if score < 60:
            car.update(ct_result="DEFAVORABLE_MAJEURE" if score >= 40 else "DEFAVORABLE_CRITIQUE",
                       ct_counts={"major" if score >= 40 else "critical": 1},
                       why="Défaillance du système de freinage", effective_price=None)
        else:
            ct = dict(result="FAVORABLE", date=(today - timedelta(days=14)).isoformat(), km=km-120,
                      defects=defects, more=0, nature="Périodique")
            price = dict(start=start, fees=fees, total=total, vat=0, vat_applies=False,
                         basis="start", repairs=0, ct_redo=0, fee_rate=0.144)
            reasons = [
                dict(text="CT favorable, " + ("un défaut mineur" if defects else "sans défaillance"),
                     code="ct_favorable", params=dict(n=len(defects)), src="contrôle technique", pillar="État", pts=7),
                dict(text="Coût estimé sous la médiane des véhicules comparables", code="value",
                     params=dict(below=True), src="comparables", pillar="Prix", pts=round((score-57)*.30, 1))]
            detail = dict(price=price, ct=ct, ct_doc="parsed", reasons=reasons, damages=[],
                          score=dict(llm=0, before_cap=score), value=dict(known=True), incomplete=[])
            if fuel == "Électrique":
                detail["battery"] = dict(soh=92, source="certificate", leased=False)
            car.update(subtitle=trim, confidence="full", pillars={"Fiabilité": score+3, "État": score+3, "Prix": score-7},
                       detail=detail, reasons=reasons)
        rows.append(car)
    return dict(schema=2, demo=True, generated_at=now.isoformat(), sale=sale,
                crawl=dict(status="ok"), llm=dict(enabled=False), counts=dict(green=6, yellow=5, red=4),
                provisional=False, top=rows[:6], cards=rows[6:11], compact=rows[11:],
                scoring=dict(green_min=80, yellow_min=60, weights={"Fiabilité": 35, "État": 35, "Prix": 30}))


if __name__ == "__main__":
    path = Path(__file__).resolve().parents[1] / "data/demo/snapshot/latest.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(snapshot(datetime.now(timezone.utc)), ensure_ascii=False), encoding="utf-8")
    print(f"Fictional snapshot saved to {path}")
