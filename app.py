import os
import csv
import io
import json
import hmac
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from flask import Flask, Response, jsonify, redirect, render_template_string, request, url_for
from sqlalchemy import create_engine, text

ROOT = Path(__file__).resolve().parent
app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024
db_url = os.getenv("DATABASE_URL", "sqlite:///efi.db").replace("postgres://", "postgresql://", 1)
engine = create_engine(db_url, pool_pre_ping=True)

FIELDS = ["item_id", "billing_id", "bm_id", "billing_date", "operation_date",
          "branch", "client", "generator", "city", "state", "origin",
          "product", "service", "unit", "collected", "quantity", "amount",
          "vehicle_id", "plate", "driver", "transporter", "schedule_id", "collect_id", "scheduled_date", "attendance_start", "attendance_end", "due_date"]
NUMERIC = {"collected", "quantity", "amount"}
FILTERS = ["branch", "state", "city", "plate", "driver", "transporter", "origin", "product", "service"]
MANUAL_SMF = "r.bm_id IN ('100538','100524','100969','100966','100905','100493','100494','100457','100900','100567','100511','100523','100491','100481','100539','100501','100542','100485','100460','100579','100499','100527','100564','100522','100979','100554','100507','100895','100897','100526','100529','100531','100471','100540','100525','100559','100557','100465','100477','100551','100562','100502','100896','100975','100469','100479','100489','100484','100541','100532','100560','100553','100971','100545','100968','100459','100546','100537','100548','100533','100575','100543','100476','100518','100965','100563','100576','100570','100475','100513','100486','100500','100449','100568','100967','100468','100473','100578','100550','100488','100512','100482','100495','100521','100561','100572','100549','100487','100970','100463','100450','100901','100467','100552','100464','100453','100506','100510','100528','100573','100898','100448','100569','100574','100505','100498','100972','100480','100503','100461','100520','100451','100462','100536','100556','100571','100458','100544','100474','100504','100973','100492','100547','100899','100565','100483','100490','100519','100508','100496','100978','100577','100903','100530','100904','100902','100456','100534','100466','100976','100478','100974','100535') AND r.billing_date LIKE '2026-09-%' AND UPPER(TRIM(r.service))='COBRANÇA DE MENSALIDADE DE SETEMBRO' AND UPPER(TRIM(r.origin)) IN ('SERVIÇO','SERVICO') AND COALESCE(r.schedule_id,'')=''"
MANUAL_SMF = "(" + MANUAL_SMF + ") OR (UPPER(TRIM(COALESCE(r.service,'')))='SERVIÇO DE HIDROJATEAMENTO' AND UPPER(TRIM(COALESCE(r.origin,''))) IN ('SERVIÇO','SERVICO') AND COALESCE(r.schedule_id,'')='' AND COALESCE(r.plate,'')='' AND COALESCE(r.vehicle_id,'')='')"
SERVICE_FAMILY = "CASE UPPER(TRIM(COALESCE(r.service,''))) WHEN 'TAXA DE MOBILIDADE DE HIDROVÁCUO' THEN 'HIDRO' WHEN 'COLETA MENSAL' THEN 'BAÚ' WHEN 'SERVIÇO DE COLETA BIMESTRAL' THEN 'BAÚ' WHEN 'LOCAÇÃO DE CAÇAMBA 39 M3' THEN 'ROLLON' WHEN 'LOCACAO DE CONTEINER 39M3' THEN 'ROLLON' WHEN 'TRANSPORTE DE RESÍDUOS CLASSE II' THEN 'ROLLON' END"
PLATE_RAW = "regexp_replace(UPPER(COALESCE(r.plate,'')),'[^A-Z0-9]','','g')"
PLATE_SQL = "CASE WHEN regexp_replace(UPPER(COALESCE(r.plate,'')),'[^A-Z0-9]','','g') ~ '^[A-Z]{3}[0-9]{4}$' THEN substr(regexp_replace(UPPER(COALESCE(r.plate,'')),'[^A-Z0-9]','','g'),1,4)||translate(substr(regexp_replace(UPPER(COALESCE(r.plate,'')),'[^A-Z0-9]','','g'),5,1),'0123456789','ABCDEFGHIJ')||substr(regexp_replace(UPPER(COALESCE(r.plate,'')),'[^A-Z0-9]','','g'),6,2) ELSE regexp_replace(UPPER(COALESCE(r.plate,'')),'[^A-Z0-9]','','g') END"
def valid_type_sql(expr):
    return "CASE WHEN UPPER(TRIM(COALESCE("+expr+",''))) NOT LIKE '%/%' AND (UPPER("+expr+") LIKE 'BAÚ%' OR UPPER("+expr+") LIKE 'BAU%' OR UPPER("+expr+") LIKE 'HIDRO%' OR UPPER("+expr+") LIKE 'GRANELEIRO%' OR UPPER("+expr+") LIKE 'ROLLON%' OR UPPER("+expr+") LIKE 'ROLL ON%') THEN "+expr+" END"

TYPE_SQL = "CASE WHEN ("+MANUAL_SMF+") THEN 'HIDRO COM JULIETA' WHEN r.vehicle_id IN ('86','98') OR ("+PLATE_SQL+")='RWE2C57' OR f.plate='RWE2C57' THEN 'HIDRO' ELSE COALESCE("+",".join(valid_type_sql(x) for x in ("fc.vehicle_type","fi.vehicle_type","fp.vehicle_type","f.vehicle_type"))+",'Não classificado') END"
FAMILY_SQL = "CASE WHEN UPPER("+TYPE_SQL+") LIKE 'BAÚ%' OR UPPER("+TYPE_SQL+") LIKE 'BAU%' THEN 'BAÚ' WHEN UPPER("+TYPE_SQL+") LIKE 'HIDRO%' THEN 'HIDRO' WHEN UPPER("+TYPE_SQL+") LIKE 'GRANELEIRO%' THEN 'GRANELEIRO' WHEN UPPER("+TYPE_SQL+") LIKE 'ROLLON%' OR UPPER("+TYPE_SQL+") LIKE 'ROLL ON%' THEN 'ROLLON' ELSE 'Não classificado' END"
DIMS = {
    "city": "COALESCE(NULLIF(r.city,''),'Não identificada')",
    "state": "COALESCE(NULLIF(r.state,''),'Não identificado')",
    "region": "COALESCE(NULLIF(rg.region,''),'Não classificada')",
    "branch": "CASE WHEN UPPER(TRIM(r.branch)) IN ('CANAÃ NORTE RESÍDUOS LTDA','CANAÃ NORTE RESÍDUOS LTDA.','CANAÃ NORTE RESIDUOS LTDA','CANAÃ NORTE RESIDUOS LTDA.','ECOSUPPLY RECICLADORA DO NORTE LTDA','ECOSUPPLY RECICLADORA DO NORTE LTDA.') THEN 'ECOSUPPLY RECICLADORA DO NORTE LTDA.' ELSE COALESCE(NULLIF(r.branch,''),'Não identificada') END",
    "client": "COALESCE(NULLIF(r.client,''),'Não identificado')",
    "generator": "COALESCE(NULLIF(r.generator,''),'Não identificada')",
    "origin": "COALESCE(NULLIF(r.origin,''),'Não identificada')",
    "product": "COALESCE(NULLIF(r.product,''),'Não identificado')",
    "service": "COALESCE(NULLIF(r.service,''),'Não identificado')",
    "plate": "CASE WHEN ("+MANUAL_SMF+") THEN 'SMF3E08' ELSE COALESCE(NULLIF(("+PLATE_SQL+"),''),NULLIF(f.plate,''),'Sem vínculo') END",
    "vehicle_type": TYPE_SQL,
    "driver": "COALESCE(NULLIF(r.driver,''),'Sem vínculo')",
    "transporter": "CASE (CASE WHEN r.transporter IN ('1','2','3','6') THEN '6' ELSE r.transporter END) WHEN '5' THEN '5 · ECOSUPPLY RECICLADORA LTDA.' WHEN '6' THEN '6 · ECOSUPPLY RECICLADORA DO NORTE LTDA.' ELSE COALESCE(NULLIF(r.transporter,''),'Sem vínculo') END",
}
LABELS = {"city":"Cidade", "state":"UF", "region":"Região", "branch":"Filial",
          "client":"Cliente", "generator":"Geradora", "origin":"Origem",
          "product":"Produto", "service":"Serviço", "plate":"Placa",
          "vehicle_type":"Tipo de veículo", "driver":"Motorista", "transporter":"Transportadora"}

def norm_plate(value):
    key = "".join(ch for ch in str(value or "").upper() if ch.isalnum())
    if len(key)==7 and key[:3].isalpha() and key[3:].isdigit(): key=key[:4]+"ABCDEFGHIJ"[int(key[4])]+key[5:]
    return key

def setup_database():
    with engine.begin() as db:
        db.execute(text("CREATE TABLE IF NOT EXISTS sisgr_detail_cache (cache_key VARCHAR(200) PRIMARY KEY, payload TEXT NOT NULL, expires_at DOUBLE PRECISION NOT NULL)"))
        db.execute(text("CREATE TABLE IF NOT EXISTS fleet (vehicle_id VARCHAR(40) PRIMARY KEY, plate VARCHAR(20) NOT NULL, vehicle_type VARCHAR(100) NOT NULL)"))
        db.execute(text("CREATE TABLE IF NOT EXISTS fleet_plates (plate VARCHAR(20) PRIMARY KEY, vehicle_type VARCHAR(100) NOT NULL)"))
        db.execute(text("CREATE TABLE IF NOT EXISTS regions (city VARCHAR(200) NOT NULL, state VARCHAR(5) NOT NULL, region VARCHAR(150), PRIMARY KEY(city,state))"))
        db.execute(text("CREATE TABLE IF NOT EXISTS revenue (item_id VARCHAR(150) PRIMARY KEY, billing_id VARCHAR(80) NOT NULL, bm_id VARCHAR(80), billing_date VARCHAR(10) NOT NULL, operation_date VARCHAR(10), branch VARCHAR(150), client VARCHAR(250), generator VARCHAR(250), city VARCHAR(150), state VARCHAR(5), origin VARCHAR(80), product VARCHAR(250), service VARCHAR(250), unit VARCHAR(30), collected NUMERIC(20,4), quantity NUMERIC(20,4), amount NUMERIC(20,2), vehicle_id VARCHAR(40), plate VARCHAR(20), driver VARCHAR(250), transporter VARCHAR(250), schedule_id VARCHAR(80), collect_id VARCHAR(80))"))
        from sqlalchemy import inspect
        existing = {c["name"] for c in inspect(db).get_columns("revenue")}
        for column in ("scheduled_date", "attendance_start", "attendance_end", "due_date"):
            if column not in existing:
                db.execute(text("ALTER TABLE revenue ADD COLUMN " + column + " VARCHAR(40)"))
        source = ROOT / "data" / "veiculos_exportados.json"
        if source.exists():
            vehicles = json.loads(source.read_text(encoding="utf-8"))["vehicles"]
            by_plate = {}
            for vehicle in vehicles:
                item = {"id":str(vehicle["id"]), "plate":norm_plate(vehicle["place_number"]), "type":str(vehicle["vehicle_type"]).strip()}
                db.execute(text("INSERT INTO fleet(vehicle_id,plate,vehicle_type) VALUES(:id,:plate,:type) ON CONFLICT(vehicle_id) DO UPDATE SET plate=excluded.plate,vehicle_type=excluded.vehicle_type"), item)
                if item["plate"] in by_plate and by_plate[item["plate"]] != item["type"]:
                    by_plate[item["plate"]] = "Não classificado"
                    continue
                by_plate[item["plate"]] = item["type"]
            for plate, vehicle_type in by_plate.items():
                db.execute(text("INSERT INTO fleet_plates(plate,vehicle_type) VALUES(:plate,:type) ON CONFLICT(plate) DO UPDATE SET vehicle_type=excluded.vehicle_type"), {"plate":plate,"type":vehicle_type})
        db.execute(text("CREATE TABLE IF NOT EXISTS fleet_cost_types (plate VARCHAR(20) PRIMARY KEY, vehicle_type VARCHAR(100) NOT NULL)"))
        source = ROOT / "data" / "rotas_custos.txt"
        if source.exists():
            types = {}
            for line in source.read_text(encoding="utf-8").splitlines():
                if not line.strip(): continue
                plate, kind, rate, routes = line.split("|", 3)
                key = norm_plate(plate)
                if key in types and types[key] != kind.strip(): raise ValueError("Tipo divergente na tabela de custos: " + key)
                types[key] = kind.strip()
            if "DAH7H63" in types: types["DAH7763"] = types["DAH7H63"]
            db.execute(text("DELETE FROM fleet_cost_types"))
            for plate, kind in types.items():
                db.execute(text("INSERT INTO fleet_cost_types(plate,vehicle_type) VALUES(:plate,:kind)"), {"plate":plate,"kind":kind})
        source = ROOT / "data" / "regioes.csv"
        if source.exists():
            with source.open(encoding="utf-8-sig", newline="") as file:
                for row in csv.DictReader(file, delimiter=";"):
                    if not row.get("Cidade") or not row.get("UF"):
                        continue
                    db.execute(text("INSERT INTO regions(city,state,region) VALUES(:city,:state,:region) ON CONFLICT(city,state) DO UPDATE SET region=excluded.region"), {
                        "city":row["Cidade"].strip().upper(), "state":row["UF"].strip().upper(), "region":(row.get("Região") or "").strip()})

setup_database()

@app.before_request
def require_password():
    if request.path == "/health":
        return
    expected = os.getenv("APP_PASSWORD")
    if not expected:
        return "Configure APP_PASSWORD no serviço antes de utilizar o EFI.", 503
    supplied = (request.authorization.password if request.authorization else "") or ""
    if not hmac.compare_digest(supplied, expected):
        return Response("Autenticação necessária", 401, {"WWW-Authenticate": 'Basic realm="Ecosupply EFI"'})

def conditions():
    year = request.args.get("year", "2026").strip()
    if len(year) != 4 or not year.isdigit():
        year = "2026"
    sql = ["r.billing_date LIKE :year"]
    params = {"year": year + "%"}
    month = request.args.get("month", "")
    if month in {f"{n:02d}" for n in range(1,13)}:
        sql.append("substr(r.billing_date,6,2)=:month")
        params["month"] = month
    for field in FILTERS:
        value = request.args.get(field, "")
        if value:
            sql.append("r.transporter IN ('1','2','3','6')" if field=="transporter" and value in ("1","2","3","6") else (DIMS[field] if field in ("branch","plate") else "r."+field) + "=:" + field)
            if not (field=="transporter" and value in ("1","2","3","6")):params[field] = norm_plate(value) if field=="plate" else value
    return " AND ".join(sql), params, year

def base_query(where):
    return (" FROM revenue r LEFT JOIN fleet f ON r.vehicle_id=f.vehicle_id"
            " LEFT JOIN fleet_plates fp ON COALESCE(NULLIF(("+PLATE_SQL+"),''),f.plate)=fp.plate"
            " LEFT JOIN fleet_cost_types fc ON fc.plate=COALESCE(NULLIF(("+PLATE_SQL+"),''),f.plate)"
            " LEFT JOIN fleet_cost_types fi ON fi.plate=f.plate"
            " LEFT JOIN regions rg ON UPPER(TRIM(r.city))=rg.city AND UPPER(TRIM(r.state))=rg.state"
            " WHERE " + where)

def money(value):
    return "R$ " + f"{float(value or 0):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")

def number(value):
    return f"{float(value or 0):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")

def map_data(db,base,params):
    rows=db.execute(text("SELECT r.city,r.state,SUM(r.amount),SUM(CASE WHEN UPPER(r.unit)='KG' THEN r.collected ELSE 0 END),SUM(CASE WHEN UPPER(r.unit)='L' THEN r.collected ELSE 0 END)"+base+" GROUP BY 1,2"),params)
    return [{"city":r[0],"state":r[1],"amount":float(r[2] or 0),"kg":float(r[3] or 0),"liters":float(r[4] or 0)} for r in rows]

HTML = """
<!doctype html><html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>EFI • Inteligência de Faturamento</title>
<style>
:root{font-family:system-ui,Arial;color:#183a31;background:#f3f6f5}
*{box-sizing:border-box}body{margin:0}header{background:#075d48;color:white;padding:22px 5%}
main{max-width:1280px;margin:auto;padding:24px}section{background:#fff;border:1px solid #dbe8e3;border-radius:14px;margin:18px 0;padding:22px}
h1{font-size:24px;margin:0}h2{font-size:19px;margin:0 0 14px}small,.muted{color:#60776e}
.filters{display:flex;flex-wrap:wrap;gap:8px}.filters select,.filters input,button{padding:9px;border-radius:7px;border:1px solid #c7d9d1}
button{background:#08795e;color:#fff;cursor:pointer}.metrics{display:flex;flex-wrap:wrap;gap:16px}
.metrics article{flex:1;min-width:180px;padding:15px;background:#f4faf7;border-radius:8px}
.big{font-size:26px;font-weight:700}.bars{display:grid;gap:7px}.barbg{height:11px;background:#e4efea;border-radius:8px;overflow:hidden}
.bar{height:100%;background:#108b6e}.barrow{display:flex;justify-content:space-between;gap:12px;font-size:13px}
table{width:100%;border-collapse:collapse}td,th{text-align:left;padding:9px;border-bottom:1px solid #e1e8e5;font-size:14px}
a{color:#08795e}.upload{display:flex;gap:9px;flex-wrap:wrap;align-items:center}
aside{position:fixed;inset:0 auto 0 0;width:245px;background:#103d35;color:white;padding:24px 18px}aside a{display:block;color:white;text-decoration:none;padding:12px;border-radius:8px}aside a:hover{background:#286052}.brandmark{display:inline-block;background:#fff;color:#08795e;border-radius:12px;padding:5px 12px;font-size:32px;font-weight:800}.brand{font-size:23px;font-weight:700}body>header,main{margin-left:245px}main{max-width:none}section{scroll-margin-top:15px}@media(max-width:800px){aside{position:static;width:auto}body>header,main{margin-left:0}}
aside{background:#041321;overflow-y:auto}aside .brand img{width:100%;max-width:180px;display:block;margin:auto;mix-blend-mode:normal}aside p{text-align:center;color:#a9c3d9;font-size:12px;letter-spacing:1.5px}aside a{color:#dce8f2}aside a:hover,aside a:focus{background:#18354e}body>header{background:#fff;color:#183044;border-bottom:1px solid #dce5ed}:root{background:#f3f6f8;color:#183044}
aside .brand img{mask-image:radial-gradient(ellipse 75% 75% at center,#000 54%,transparent 100%);max-width:195px}aside{background:#061522}button{background:#2466ad}a{color:#2466ad}.monthly-chart{display:grid;grid-template-columns:repeat(12,minmax(0,1fr));gap:6px;min-width:1080px}.month-col{text-align:center;font-size:12px}.month-track{height:220px;display:flex;align-items:flex-end;justify-content:center;background:repeating-linear-gradient(to top,#e5edf5 0px,#e5edf5 1px,transparent 1px,transparent 55px);border-bottom:1px solid #b8cce0}.month-fill{width:65%;background:#2466ad;border-radius:5px 5px 0 0}.month-value{font-size:11px;min-height:32px;overflow-wrap:anywhere}.category-tabs{display:flex;gap:12px;margin:12px 0}.category-tabs a{padding:10px;border:1px solid #ccdbea;border-radius:7px}.category-tabs a.active{background:#2466ad;color:white}.category-bar{height:8px;background:#2466ad;border-radius:4px}

/* EFI shared shell — compact logistics-inspired layout */
:root{--sidebar:224px;--blue:#2466ad;--green:#169875;--line:#dce5ed;--muted:#72869a;font-family:Inter,system-ui,Arial,sans-serif;font-size:13px}
aside{width:var(--sidebar);padding:22px 15px;background:#061522;display:flex;flex-direction:column;gap:8px}
aside .brand img{max-width:180px;margin:0 auto}aside p{font-size:9px;letter-spacing:1.8px;margin:0 0 16px}
aside nav{display:flex;flex-direction:column;gap:3px;border-top:1px solid #203447;padding-top:16px}
aside nav a{font-size:12px;line-height:1.45;padding:10px 12px;color:#b9cddd;border-left:3px solid transparent;border-radius:6px}
aside nav a:hover,aside nav a.active{background:#18354e;color:#fff;border-left-color:#5799d8}
.nav-label{font-size:9px;letter-spacing:1.5px;text-transform:uppercase;color:#829bb0;padding:12px 12px 5px}
body>header,main{margin-left:var(--sidebar)}body>header{padding:20px 28px;background:white;position:relative}
body>header h1{font-size:21px;font-weight:700;letter-spacing:-.35px}body>header div{font-size:12px;color:var(--muted);margin-top:4px}
main{padding:16px 24px 32px;max-width:none;min-width:0}
section{padding:18px 20px;margin:0 0 16px;border:1px solid var(--line);border-radius:8px;min-width:0;box-shadow:0 1px 2px #18304405}
h2{font-size:15px;font-weight:700;margin:0 0 12px}h3{font-size:13px;margin:16px 0 8px}p{line-height:1.5}small,.muted{color:var(--muted);font-size:11px}
.filters{gap:8px;align-items:center}.filters select,.filters input,.filters textarea,button{font:inherit;padding:8px 10px;border:1px solid #d4e0e9;border-radius:5px;max-width:100%}
.filters select{max-width:245px;background:#fff;color:#183044}.filters textarea{vertical-align:middle;min-width:180px}
button{background:var(--blue);border-color:var(--blue);font-weight:600}button:hover{filter:brightness(.94)}
.metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px}
.metrics article{background:#fff;border:1px solid var(--line);border-radius:7px;padding:15px;min-width:0}
.big{font-size:clamp(18px,1.65vw,27px);font-weight:700;letter-spacing:-.6px;font-variant-numeric:tabular-nums;overflow-wrap:anywhere;margin-top:6px}
table{font-variant-numeric:tabular-nums}td,th{font-size:12px;padding:9px 10px;border-bottom:1px solid #e8eef3}th{background:#f5f8fb;color:#38516a;font-weight:650}tbody tr:hover{background:#f5f8fb}
.barbg{height:7px;background:#e8eef3;margin:5px 0 10px}.barrow{font-size:12px}.bar{border-radius:4px}
.monthly-chart{min-width:960px;gap:8px}.month-track{height:190px}.month-col{font-size:11px}.month-fill{border-radius:3px 3px 0 0}
#ranking{overflow:auto}#ranking table{min-width:420px}
@media(min-width:1450px){main{padding:20px 28px 36px}section{padding:20px 24px}}
@media(max-width:800px){aside{position:static;width:auto;padding:12px}aside .brand img{max-width:140px}aside nav{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));padding-top:8px}aside p{margin-bottom:4px}.nav-label{grid-column:1/-1}body>header,main{margin-left:0}main{padding:12px}section{padding:14px}.metrics{grid-template-columns:repeat(auto-fit,minmax(140px,1fr))}}
</style></head><body><aside><div class="brand"><img alt="Ecosupply" src="data:image/jpeg;base64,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"></div><p>INTELIGÊNCIA FINANCEIRA</p><nav><div class="nav-label">Acompanhamento</div><a href="#overview">▦ Visão geral</a><a href="#conciliation">⇄ Conciliação</a><a href="{{url_for('index',**args.to_dict(flat=True))}}#branch-view">▤ Faturamento por filial</a><a href="{{url_for('index',**args.to_dict(flat=True))}}#transporter-view">▤ Faturamento por transportador</a><a href="#ranking">▥ Faturamento e rankings</a><a href="{{url_for('revenue_types',**args.to_dict(flat=True))}}">▥ Faturamento por tipo</a><a href="/simulador-custos">▥ Simulador de custo logístico</a><a href="/faturamento-rotas">▥ Faturamento × Custo por rota</a><div class="nav-label">Cadastros e controle</div><a href="/cadastro-rotas">▤ Cadastro de rotas e custos</a><a href="#map">◈ Mapas e regiões</a><a href="#audit">✓ Auditoria</a><a href="/sisgr/mensal">↻ Importar SISGR</a></nav></aside><script>document.addEventListener("DOMContentLoaded",function(){function mark(){document.querySelectorAll("aside nav a").forEach(function(a){var u=new URL(a.href,location.href);a.classList.toggle("active",u.pathname===location.pathname&&(u.hash===location.hash||(!location.hash&&u.hash==="#overview")));});}mark();window.addEventListener("hashchange",mark);});</script>
<header><h1>ECOSUPPLY | EFI</h1><div>Inteligência de Faturamento • Dados efetivamente importados</div></header>
<main><section id="overview"><form class="filters" method="get">
<input name="year" value="{{year}}" size="5" aria-label="Ano">
<select name="month"><option value="">Todos os meses</option>{% for m in months %}<option value="{{m}}" {% if args.get('month')==m %}selected{% endif %}>{{m}}</option>{% endfor %}</select>
{% for k, values in options.items() %}<select name="{{k}}"><option value="">{{labels[k]}}: todos</option>{% for value in values %}<option value="{{value}}" {% if args.get(k)==value %}selected{% endif %}>{{"6 · ECOSUPPLY RECICLADORA DO NORTE LTDA." if k=="transporter" and value=="6" else "5 · ECOSUPPLY RECICLADORA LTDA." if k=="transporter" and value=="5" else value}}</option>{% endfor %}</select>{% endfor %}
<select name="dim">{% for k in dims %}<option value="{{k}}" {% if dim==k %}selected{% endif %}>Por {{labels[k]}}</option>{% endfor %}</select>
<button>Aplicar filtros</button></form></section>
<section><div class="metrics"><article><div class="muted">Receita atribuída aos itens</div><div class="big">{{money(total)}}</div></article>
<article><div class="muted">Faturamentos</div><div class="big">{{bills}}</div></article>
<article><div class="muted">Itens do BM / receita</div><div class="big">{{count}}</div></article>
<article><div class="muted">Itens sem placa</div><div class="big">{{missing}}</div></article></div>
{% if count == 0 %}<p class="muted">Nenhum faturamento importado. A base financeira está vazia; não são exibidos valores fictícios.</p>{% endif %}</section>
<section><h2>Faturamento por mês — {{year}}</h2><p><span style="color:#2466ad">■ Cuiabá</span> &nbsp; <span style="color:#169875">■ Sinop</span></p><div style="overflow-x:auto"><div class="monthly-chart" style="padding-top:28px">{% for m,c,n in monthly %}<div class="month-col"><div class="month-track" style="display:flex;align-items:flex-end;justify-content:center;gap:3px">{% for v,color,label in [(c,'#2466ad','Cuiabá'),(n,'#169875','Sinop')] %}<div class="month-fill" title="{{label}}: {{money(v)}}" style="position:relative;width:46%;background:{{color}};height:{{pct(v,peak) if v>0 else 0}}%;min-height:{{'18px' if v>0 else '0'}};overflow:visible">{% if v>0 %}<span style="position:absolute;left:50%;bottom:calc(100% + {{3 if loop.first else 16}}px);transform:translateX(-50%);white-space:nowrap;color:{{color}};font-size:9px;font-weight:700">{{money(v)}}</span>{% elif v<0 %}<span style="position:absolute;bottom:2px;left:50%;transform:translateX(-50%);font-size:10px;color:{{color}}">{{money(v)}}</span>{% endif %}</div>{% endfor %}</div><b>{{['Jan','Fev','Mar','Abr','Mai','Jun','Jul','Ago','Set','Out','Nov','Dez'][loop.index0]}}</b></div>{% endfor %}</div></div><small>Comparação por empresa faturadora: Ecosupply Recicladora (Cuiabá) e Ecosupply Norte (Sinop). Outras filiais não entram neste gráfico. Valores negativos aparecem no rótulo.</small></section>
<section id="conciliation"><h2>Filial faturadora × transportadora</h2><p class="muted">Receita dos mesmos itens em duas perspectivas; não somar os totais entre si. Empresa faturadora conforme cadastro SISGR.</p><div class="metrics">{% for title,groups in [('Faturamento por filial',branches),('Receita por transportadora',transporters)] %}<article id="{{'branch-view' if loop.first else 'transporter-view'}}"><h2>{{title}}</h2><table>{% for name,value in groups %}<tr><td>{{name}}</td><td>{{money(value)}}</td></tr>{% endfor %}</table></article>{% endfor %}</div><h2>Matriz de conciliação</h2><div style="overflow:auto"><table><tr><th>Faturadora</th>{% for t,v in transporters %}<th>{{t}}</th>{% endfor %}<th>Total</th></tr>{% for b,v in branches %}<tr><th>{{b}}</th>{% for t,tv in transporters %}<td>{{money(matrix.get((b,t),0))}}</td>{% endfor %}<th>{{money(v)}}</th></tr>{% endfor %}<tr><th>Total</th>{% for t,v in transporters %}<th>{{money(v)}}</th>{% endfor %}<th>{{money(total)}}</th></tr></table></div></section><section id="ranking"><h2>Faturamento por {{labels[dim]}}</h2><table><thead><tr><th>Grupo</th><th>Receita</th>{% if dim=="city" %}<th>Volume (ton)</th><th>R$/ton</th>{% else %}<th>Itens</th>{% endif %}</tr></thead>
<tbody>{% for name,value,n in ranking %}<tr><td>{% if dim=="city" and name=="Não identificada" %}<a href="{{url_for('unknown_city',**args.to_dict(flat=True))}}">{{name}}</a>{% else %}{{name}}{% endif %}</td><td>{{money(value)}}</td>{% if dim=="city" %}{% set t,rev=city_metrics.get(name,(0,0)) %}<td>{{number(t)}}</td><td>{{money(value/t) if t>0 else "—"}}</td>{% else %}<td>{{n}}</td>{% endif %}</tr>{% endfor %}</tbody></table>{% if dim=="city" %}<small>R$/ton = receita total da cidade dividida pelo volume coletado em toneladas. Inclui serviços, franquias e demais receitas; litros não são convertidos em massa.</small>{% endif %}</section>
<section id="map"><h2>Mapa de faturamento — Mato Grosso</h2><select id="mapmode"><option value="city">Por cidade</option><option value="region">Por região</option></select><p id="mapinfo" class="muted">Selecione uma cidade no mapa.</p><svg id="revenue-map" viewBox="0 0 800 650" style="width:100%;max-height:650px"></svg><p class="muted">Malha da logística: MT. Demais estados permanecem nas tabelas.</p></section><script>const mapRows={{maprows|tojson}};</script><script src="/static/revenue-map.js"></script><section><h2>Volumes por unidade</h2><table><thead><tr><th>Unidade</th><th>Quantidade dos itens de coleta</th><th>Coletado</th></tr></thead><tbody>
{% for unit,quantity,collected in volumes %}<tr><td>{{unit or 'Não informada'}}</td><td>{{number(quantity)}}</td><td>{{number(collected)}}</td></tr>{% endfor %}</tbody></table></section>
<section id="audit"><h2>Auditoria e importação</h2><p><a href="/sisgr/mensal">Importação mensal — lotes de teste</a></p><p><a href="/sisgr/diagnostico">Testar conexão SISGR</a></p><form action="/sisgr/piloto" method="post"><button>Atualizar SISGR — prévia piloto</button></form><form action="/sisgr/piloto" method="post"><input type="hidden" name="save" value="1"><button>Gravar faturamento piloto 105595</button></form><p><a href="{{url_for('export_csv',**args.to_dict(flat=True))}}">Exportar CSV detalhado</a> · <a href="/fleet">Consultar frota oficial importada</a></p>
<p class="muted">O valor exibido é a soma dos itens importados, não uma confirmação do faturamento fiscal completo no SISGR.</p>
<form class="upload" action="/import/revenue" method="post" enctype="multipart/form-data"><label>CSV de itens faturados <input type="file" name="file" accept=".csv" required></label><button>Importar ou atualizar</button></form></section></main></body></html>
"""

@app.get("/")
def index():
    where, params, year = conditions()
    base = base_query(where)
    months = [f"{n:02d}" for n in range(1, 13)]
    dim = request.args.get("dim", "city")
    if dim not in DIMS:
        dim = "city"
    with engine.connect() as db:
        total, count, bills, missing = db.execute(text(
            "SELECT COALESCE(SUM(r.amount),0),COUNT(*),COUNT(DISTINCT r.billing_id),"
            "COALESCE(SUM(CASE WHEN r.plate IS NULL OR r.plate='' THEN 1 ELSE 0 END),0)"
            + base), params).one()
        monthly_map = {(row[0],row[1]):row[2] for row in db.execute(text(
            "SELECT substr(r.billing_date,6,2),"+DIMS["branch"]+",COALESCE(SUM(r.amount),0)" + base + " GROUP BY 1,2"),params)}
        ranking = db.execute(text("SELECT "+DIMS[dim]+",COALESCE(SUM(r.amount),0),COUNT(*)"
            +base+" GROUP BY 1 ORDER BY 2 DESC LIMIT 200"),params).all()
        mass = "UPPER(TRIM(r.unit)) IN ('KG','T','TON') AND UPPER(COALESCE(r.service,'')) NOT LIKE '%FRANQUIA%'"
        tons = "CASE WHEN "+mass+" THEN COALESCE(r.collected,0)*CASE WHEN UPPER(TRIM(r.unit))='KG' THEN 0.001 ELSE 1 END ELSE 0 END"
        city_metrics = {row[0]:(row[1],row[2]) for row in db.execute(text("SELECT "+DIMS["city"]+",SUM("+tons+"),SUM(CASE WHEN "+mass+" THEN r.amount ELSE 0 END)"+base+" GROUP BY 1"),params)} if dim=="city" else {}
        volumes = db.execute(text("SELECT r.unit,SUM(CASE WHEN UPPER(r.origin)='COLETA' THEN r.quantity ELSE 0 END),SUM(r.collected)"+base+" AND UPPER(TRIM(r.unit)) IN ('KG','L','M3','M³','T','TON') AND UPPER(COALESCE(r.service,'')) NOT LIKE '%FRANQUIA%' GROUP BY 1"),params).all()
        maprows=map_data(db,base,params)
        pairs=db.execute(text("SELECT "+DIMS["branch"]+","+DIMS["transporter"]+",SUM(r.amount)"+base+" GROUP BY 1,2"),params).all()
        matrix={(b,t):v for b,t,v in pairs}
        branches=sorted([(b,sum(v for x,t,v in pairs if x==b)) for b in {x for x,t,v in pairs}])
        transporters=sorted([(t,sum(v for b,x,v in pairs if x==t)) for t in {x for b,x,v in pairs}])
        options = {field:[r[0] for r in db.execute(text("SELECT DISTINCT "+field+
                   " FROM revenue WHERE "+field+" IS NOT NULL AND "+field+"<>'' ORDER BY 1 LIMIT 400"))]
                   for field in FILTERS}
        options["branch"]=[r[0] for r in db.execute(text("SELECT DISTINCT "+DIMS["branch"]+" FROM revenue r ORDER BY 1"))]
        options["transporter"]=sorted({("6" if v in ("1","2","3","6") else v) for v in options["transporter"]})
    monthly = [(m,sum(v for (mo,br),v in monthly_map.items() if mo==m and br.strip().upper().rstrip(".")=="ECOSUPPLY RECICLADORA LTDA"),sum(v for (mo,br),v in monthly_map.items() if mo==m and br.strip().upper().rstrip(".")=="ECOSUPPLY RECICLADORA DO NORTE LTDA")) for m in months]
    peak = max([float(v) for _,c,n in monthly for v in (c,n)]+[1])
    return render_template_string(HTML, year=year, args=request.args, options=options,
                                  dims=DIMS,dim=dim,labels=LABELS,months=months,
                                  total=total,count=count,bills=bills,missing=missing,
                                  monthly=monthly,ranking=ranking,city_metrics=city_metrics,volumes=volumes,money=money,
                                  branches=branches,transporters=transporters,matrix=matrix,maprows=maprows,number=number,peak=peak,pct=lambda v,p:100*float(v)/p)

@app.get("/faturamento-tipo")
def revenue_types():
    where,params,year=conditions()
    origin="CASE UPPER(TRIM(COALESCE(r.origin,''))) WHEN 'VENDA' THEN 'Venda' WHEN 'COLETA' THEN 'Coleta' WHEN 'SERVIÇO' THEN 'Serviço' WHEN 'SERVICO' THEN 'Serviço' ELSE 'Placa terceira' END"
    branch="CASE UPPER(TRIM("+DIMS["branch"]+")) WHEN 'ECOSUPPLY RECICLADORA LTDA.' THEN 'Cuiabá' WHEN 'ECOSUPPLY RECICLADORA LTDA' THEN 'Cuiabá' WHEN 'ECOSUPPLY RECICLADORA DO NORTE LTDA.' THEN 'Sinop' ELSE "+DIMS["branch"]+" END"
    activity="CASE WHEN ("+MANUAL_SMF+") THEN 'Operacional — HIDRO' WHEN ("+origin+")='Coleta' OR (("+origin+")='Serviço' AND (COALESCE(TRIM(r.plate),'')<>'' OR COALESCE(TRIM(f.plate),'')<>'')) THEN 'Operacional — ' || "+FAMILY_SQL+" WHEN ("+origin+")='Serviço' AND ("+SERVICE_FAMILY+") IS NOT NULL THEN 'Operacional — ' || ("+SERVICE_FAMILY+") ELSE "+origin+" END"
    with engine.connect() as db:
        rows=db.execute(text("SELECT substr(r.billing_date,6,2),"+branch+","+origin+","+activity+",SUM(r.amount)"+base_query(where)+" GROUP BY 1,2,3,4"),params).all()
        options={field:[r[0] for r in db.execute(text("SELECT DISTINCT "+field+" FROM revenue WHERE "+field+" IS NOT NULL AND "+field+"<>'' ORDER BY 1 LIMIT 400"))] for field in FILTERS}
        options["branch"]=[r[0] for r in db.execute(text("SELECT DISTINCT "+DIMS["branch"]+" FROM revenue r ORDER BY 1"))]
        options["transporter"]=sorted({("6" if v in ("1","2","3","6") else v) for v in options["transporter"]})
    branches=["Cuiabá","Sinop"]+sorted({r[1] for r in rows}-{"Cuiabá","Sinop"})
    origins=["Venda","Coleta","Serviço","Placa terceira"]
    activities=sorted({r[3] for r in rows if r[3].startswith("Operacional — ")})+["Venda","Serviço","Placa terceira"]
    def aggregate(index,keys):
        return [(k,[sum(r[4] or 0 for r in rows if r[index]==k and r[1]==b) for b in branches]) for k in keys]
    matrix=aggregate(2,origins)
    detail=aggregate(3,activities)
    totals=[sum(r[4] or 0 for r in rows if r[1]==b) for b in branches]
    selected=request.args.get("tipo","Todas")
    if selected not in ["Todas"]+origins:selected="Todas"
    months=[f"{n:02d}" for n in range(1,13)]
    monthly=[(m,[sum(r[4] or 0 for r in rows if r[0]==m and r[1]==b and (selected=="Todas" or r[2]==selected)) for b in branches[:2]]) for m in months]
    peak=max([float(v) for m,vs in monthly for v in vs]+[1])
    detail_peak=max([abs(float(v)) for k,vs in detail for v in vs]+[1])
    head=HTML.split("<header>",1)[0]
    for anchor in ("overview","conciliation","ranking","map","audit"):head=head.replace('href="#'+anchor+'"','href="/#'+anchor+'"')
    template=head+"""<header><h1>Faturamento por tipo</h1><div>Origem da receita e modalidade operacional por filial</div></header><main>
    <section><form class="filters"><input name="year" value="{{year}}" size="5"><select name="month"><option value="">Todos os meses</option>{% for m in months %}<option value="{{m}}" {{'selected' if args.get('month')==m else ''}}>{{m}}</option>{% endfor %}</select>{% for k,values in options.items() %}<select name="{{k}}"><option value="">{{labels[k]}}: todos</option>{% for v in values %}<option value="{{v}}" {{'selected' if args.get(k)==v else ''}}>{{v}}</option>{% endfor %}</select>{% endfor %}<button>Aplicar filtros</button></form></section>
    <section><h2>Faturamento mensal por origem — {{year}}</h2><form method="get">{% for k,v in args.items() if k!='tipo' %}<input type="hidden" name="{{k}}" value="{{v}}">{% endfor %}<select name="tipo" onchange="this.form.submit()">{% for o in ['Todas']+origins %}<option {{'selected' if o==selected else ''}}>{{o}}</option>{% endfor %}</select></form><p><span style="color:#2466ad">■ Cuiabá</span> &nbsp; <span style="color:#169875">■ Sinop</span></p><div style="overflow-x:auto"><div class="monthly-chart" style="padding-top:30px">{% for m,vs in monthly %}<div class="month-col"><div class="month-track" style="gap:3px">{% for v in vs %}{% set color=['#2466ad','#169875'][loop.index0] %}<div class="month-fill" title="{{money(v)}}" style="position:relative;width:46%;background:{{color}};height:{{100*(v|float)/peak if v>0 else 0}}%;overflow:visible">{% if v %}<span style="position:absolute;bottom:calc(100% + {{3 if loop.first else 16}}px);left:50%;transform:translateX(-50%);white-space:nowrap;font-size:9px;color:{{color}};font-weight:700">{{money(v)}}</span>{% endif %}</div>{% endfor %}</div><b>{{['Jan','Fev','Mar','Abr','Mai','Jun','Jul','Ago','Set','Out','Nov','Dez'][loop.index0]}}</b></div>{% endfor %}</div></div><small>Gráfico mensal: Cuiabá e Sinop. Seletor de origem afeta somente este gráfico.</small></section>
    <section><h2>Faturamento mensal por tipo de caminhão</h2><div class="filters"><select id="efi-branch"><option value="">Geral</option>{% for b in branches %}<option>{{b}}</option>{% endfor %}</select><select id="efi-mode"><option value="money">Receita (R$)</option><option value="pct">Participação (%)</option></select></div><div id="efi-kpis" class="metrics"></div><div id="efi-legend" class="filters"></div><div style="overflow:auto"><svg id="efi-stack" viewBox="0 0 1000 340" style="width:100%;min-width:700px"></svg></div><h2>Detalhamento mensal por modalidade</h2><p><a href="{{url_for(\'audit_services\',**audit_args)}}">Auditar modalidade Serviço</a></p><div style="overflow:auto"><table id="efi-month-table" style="white-space:nowrap"></table></div><h2>Comparativo mensal por filial</h2><select id="efi-type"><option value="">Todas as modalidades</option>{% for a in activities %}<option>{{a}}</option>{% endfor %}</select><div style="overflow:auto"><svg id="efi-lines" viewBox="0 0 1000 300" style="width:100%;min-width:700px"></svg></div><small>Meses sem registros não representam faturamento confirmado igual a zero. Percentuais indisponíveis quando houver valores negativos.</small><script id="efi-data" type="application/json">{{chart_rows|tojson}}</script><script src="/static/revenue-types.js?v=4" defer></script></section>
    <section><h2>Composição por filial</h2>{% for b in branches %}{% set j=loop.index0 %}<h3>{{b}} — {{money(totals[j])}}</h3>{% for o,vs in matrix %}<div class="barrow"><span>{{o}}</span><b>{{money(vs[j])}} · {{'%.1f'|format(100*vs[j]/totals[j]) if totals[j] else '0'}}%</b></div><div class="barbg"><div class="bar" style="background:{{['#2466ad','#169875','#e5a143','#8996a3'][loop.index0]}};width:{{[100,[0,100*vs[j]/totals[j] if totals[j]>0 else 0]|max]|min}}%"></div></div>{% endfor %}{% endfor %}</section>
    {% for title,table in [('Matriz por origem',matrix),('Faturamento por modalidade — receita operacional por caminhão',detail)] %}<section><h2>{{title}}</h2><div style="overflow-x:auto"><table><tr><th>Tipo</th>{% for b in branches %}<th>{{b}}</th>{% endfor %}<th>Total</th></tr>{% for k,vs in table %}<tr><td>{% if k in ["Placa terceira","Operacional — Não classificado"] %}<a href="{{url_for('audit_modality',kind='origin' if k=='Placa terceira' else 'vehicle',**audit_args)}}">{{k}}</a>{% elif k=="Serviço" and title!="Matriz por origem" %}<a href="{{url_for(\'audit_services\',**audit_args)}}">{{k}}</a>{% else %}{{k}}{% endif %}</td>{% for v in vs %}<td>{{money(v)}}</td>{% endfor %}<td><b>{{money(vs|sum)}}</b></td></tr>{% endfor %}<tr><th>Total</th>{% for v in totals %}<th>{{money(v)}}</th>{% endfor %}<th>{{money(totals|sum)}}</th></tr></table></div></section>{% endfor %}
    <section><h2>Comparação por modalidade operacional</h2>{% for k,vs in detail %}<h3>{{k}}</h3>{% for v in vs[:2] %}<div class="barrow"><span>{{branches[loop.index0]}}</span><b>{{money(v)}}</b></div><div class="barbg"><div class="bar" style="width:{{100*(v|float|abs)/detail_peak}}%;background:{{'#2466ad' if loop.first else '#169875'}}"></div></div>{% endfor %}{% endfor %}<small>Coleta e serviço com placa identificada classificados pelo caminhão, mesmo sem agendamento; venda e serviço sem vínculo permanecem separados. A matriz por origem preserva a classificação original. Valores negativos mantidos nas tabelas; comprimento das barras representa magnitude.</small></section></main></body></html>"""
    return render_template_string(template,args=request.args,year=year,months=months,options=options,labels=LABELS,branches=branches,origins=origins,matrix=matrix,detail=detail,totals=totals,selected=selected,monthly=monthly,peak=peak,detail_peak=detail_peak,money=money,audit_args={k:v for k,v in request.args.items() if k!="kind"},chart_rows=[[r[0],r[1],r[3],float(r[4] or 0)] for r in rows])

@app.get("/auditoria/servicos")
def audit_services():
    where,params,year=conditions()
    base=base_query(where)+" AND NOT COALESCE(("+MANUAL_SMF+"),FALSE) AND UPPER(TRIM(COALESCE(r.origin,''))) IN ('SERVIÇO','SERVICO') AND NOT ((COALESCE(TRIM(r.plate),'')<>'' OR COALESCE(TRIM(f.plate),'')<>'')) AND ("+SERVICE_FAMILY+") IS NULL"
    reason="CASE WHEN COALESCE(r.vehicle_id,'')<>'' THEN 'ID veículo sem placa identificada' WHEN COALESCE(r.schedule_id,'')<>'' THEN 'Agendamento sem placa' ELSE 'Sem vínculo com veículo' END"
    with engine.connect() as db:
        summary=db.execute(text("SELECT "+DIMS["service"]+","+reason+",COUNT(*),SUM(r.amount)"+base+" GROUP BY 1,2 ORDER BY 4 DESC"),params).all()
        branches=db.execute(text("SELECT "+DIMS["branch"]+",SUM(r.amount)"+base+" GROUP BY 1 ORDER BY 2 DESC"),params).all()
        rows=db.execute(text("SELECT r.billing_id,r.bm_id,r.billing_date,"+DIMS["branch"]+",r.client,r.service,r.city,r.schedule_id,r.vehicle_id,"+DIMS["plate"]+","+reason+",r.amount"+base+" ORDER BY r.amount DESC"),params).all()
    return render_template_string("""<meta charset="utf-8"><style>body{font:14px Arial;margin:24px;color:#183044}table{border-collapse:collapse;width:100%}td,th{padding:8px;border-bottom:1px solid #dce5ed;text-align:left}th{background:#f3f6f8}input{padding:8px;margin:8px 0}</style><h1>Auditoria — Serviço sem vínculo operacional completo</h1><a href="/faturamento-tipo">Voltar</a><h2>{{money(total)}} · {{rows|length}} itens</h2><p>Mesmo critério da modalidade Serviço: origem serviço sem placa identificada, inclusive pelo cadastro do veículo. Não inclui serviços já atribuídos a caminhões ou modalidades por regra gerencial.</p><form><label>Ano <input name="year" value="{{year}}" size="5"></label><label>Mês <input name="month" value="{{month}}" placeholder="Todos" size="5"></label>{% for k,v in args.items() if k not in ['year','month'] %}<input type="hidden" name="{{k}}" value="{{v}}">{% endfor %}<button>Filtrar</button></form><h2>Por filial</h2><table>{% for b,v in branches %}<tr><td>{{b}}</td><td>{{money(v)}}</td></tr>{% endfor %}</table><h2>Ranking por serviço e motivo</h2><table><tr><th>Serviço</th><th>Motivo</th><th>Itens</th><th>Receita</th></tr>{% for service,reason,n,v in summary %}<tr><td><a href="#details" onclick="document.getElementById('search').value=this.textContent;filterRows()">{{service}}</a></td><td>{{reason}}</td><td>{{n}}</td><td>{{money(v)}}</td></tr>{% endfor %}</table><h2 id="details">Detalhamento dos faturamentos</h2><input id="search" placeholder="Buscar cliente, serviço, BM ou faturamento" size="45" oninput="filterRows()"><table id="records"><thead><tr>{% for h in ['Faturamento','BM','Data','Filial','Cliente','Serviço','Cidade','Agendamento','ID veículo','Placa','Motivo','Valor'] %}<th>{{h}}</th>{% endfor %}</tr></thead><tbody>{% for row in rows %}<tr>{% for v in row %}<td>{{money(v) if loop.last else v or '—'}}</td>{% endfor %}</tr>{% endfor %}</tbody></table><script>function filterRows(){let q=document.getElementById('search').value.toLowerCase();document.querySelectorAll('#records tbody tr').forEach(r=>r.hidden=!r.textContent.toLowerCase().includes(q))}</script>""",summary=summary,branches=branches,rows=rows,total=sum(r[-1] or 0 for r in rows),money=money,year=year,month=request.args.get("month",""),args=request.args)

@app.get("/auditoria/modalidades")
def audit_modality():
    where,params,year=conditions()
    kind=request.args.get("kind","origin")
    origin="UPPER(TRIM(COALESCE(r.origin,'')))"
    condition=origin+" NOT IN ('VENDA','COLETA','SERVIÇO','SERVICO')" if kind=="origin" else "("+origin+"='COLETA' OR ("+origin+" IN ('SERVIÇO','SERVICO') AND (COALESCE(TRIM(r.plate),'')<>'' OR COALESCE(TRIM(f.plate),'')<>''))) AND ("+FAMILY_SQL+")='Não classificado'"
    with engine.connect() as db:
        rows=db.execute(text("SELECT r.billing_id,r.bm_id,r.branch,r.client,r.origin,r.service,r.plate,r.vehicle_id,f.plate,f.vehicle_type,fp.vehicle_type,fc.vehicle_type,fi.vehicle_type,r.schedule_id,r.amount"+base_query(where)+" AND "+condition+" ORDER BY r.amount DESC"),params).all()
    return render_template_string("""<meta charset="utf-8"><h1>Auditoria de modalidades</h1><a href="/faturamento-tipo">Voltar</a> | <a href="/auditoria/franquias">Reprocessar franquias históricas</a><p>{{rows|length}} itens — {{money(total)}}</p>{% if kind=='vehicle' %}<button id="retry">Consultar veículos pendentes no SISGR</button><pre id="progress"></pre><script>document.getElementById('retry').onclick=async function(){this.disabled=true;const ids={{ids|tojson}},p=document.getElementById('progress');for(let i=0;i<ids.length;i++){try{let r=await fetch('/auditoria/veiculos/reprocessar',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:ids[i]})}),j=await r.json();p.textContent+=(i+1)+'/'+ids.length+' ID '+ids[i]+': '+(j.error||j.plate+' '+j.tipo)+'\\n'}catch(e){p.textContent+=String(e)+'\\n'}}this.disabled=false;};</script>{% endif %}<table border="1" cellpadding="6"><tr>{% for h in ['Faturamento','BM','Filial','Cliente','Origem','Serviço','Placa original','ID veículo','Placa cadastro','Tipo por ID','Tipo por placa','Tipo custos por placa','Tipo custos por ID','Agendamento','Valor'] %}<th>{{h}}</th>{% endfor %}</tr>{% for row in rows %}<tr>{% for v in row %}<td>{{money(v) if loop.last else v or '—'}}</td>{% endfor %}</tr>{% endfor %}</table>""",rows=rows,total=sum(r[-1] or 0 for r in rows),money=money,kind=kind,ids=sorted({str(r[7]) for r in rows if r[7]}))

@app.post("/auditoria/veiculos/reprocessar")
def reprocess_vehicle():
    from sisgr_sync import Client
    vid=str((request.get_json(silent=True) or {}).get("id",""))
    if not vid.isdigit(): return jsonify(error="ID inválido"),400
    with engine.connect() as db:
        exists=db.execute(text("SELECT 1 FROM revenue WHERE vehicle_id=:id LIMIT 1"),{"id":vid}).scalar()
    if not exists: return jsonify(error="ID não encontrado"),404
    try:
        v=Client().detail("vehicles",vid)
        plate=norm_plate(v.get("place_number") or v.get("placa") or v.get("plate"))
        if not plate: raise ValueError("SISGR não retornou placa")
        t=v.get("vehicle_type") or v.get("tipoVeiculo") or {}
        kind=str((t.get("name") or t.get("nome") or "") if isinstance(t,dict) else t)
        with engine.begin() as db:
            db.execute(text("INSERT INTO fleet(vehicle_id,plate,vehicle_type) VALUES(:id,:plate,:kind) ON CONFLICT(vehicle_id) DO UPDATE SET plate=excluded.plate,vehicle_type=CASE WHEN fleet.vehicle_type='' OR fleet.vehicle_type='Não classificado' OR fleet.vehicle_type LIKE '%/%' THEN excluded.vehicle_type ELSE fleet.vehicle_type END"),{"id":vid,"plate":plate,"kind":kind})
        return jsonify(plate=plate,tipo=kind)
    except Exception as e:
        return jsonify(error=str(e)),502

@app.get("/residuos-servicos")
def categories():
    where,params,year=conditions()
    base=base_query(where)
    kind=request.args.get("kind","product")
    if kind not in ("product","service"):kind="product"
    franchise="(UPPER(COALESCE(r.product,'')) LIKE '%FRANQUIA%' OR UPPER(COALESCE(r.service,'')) LIKE '%FRANQUIA%')"
    dimension="CASE WHEN "+franchise+" THEN 'Franquias' ELSE "+DIMS[kind]+" END"
    with engine.connect() as db:
        rows=db.execute(text("SELECT "+dimension+",COALESCE(SUM(r.amount),0),COUNT(*)"+base+" GROUP BY 1 ORDER BY 2 DESC"),params).all()
        options={field:[r[0] for r in db.execute(text("SELECT DISTINCT "+field+" FROM revenue WHERE "+field+" IS NOT NULL AND "+field+"<>'' ORDER BY 1 LIMIT 400"))] for field in FILTERS}
        options["branch"]=[r[0] for r in db.execute(text("SELECT DISTINCT "+DIMS["branch"]+" FROM revenue r ORDER BY 1"))]
        options["transporter"]=sorted({("6" if v in ("1","2","3","6") else v) for v in options["transporter"]})
    total=sum(r[1] for r in rows)
    peak=max([abs(float(r[1])) for r in rows]+[1])
    args=request.args.to_dict(flat=True)
    args.pop("kind",None)
    head=HTML.split("<header>",1)[0].replace('href="#overview"','href="/#overview"').replace('href="#conciliation"','href="/#conciliation"').replace('href="#ranking"','href="/#ranking"').replace('href="#map"','href="/#map"').replace('href="#audit"','href="/#audit"')
    template=head+"""<header><h1>Resíduos e serviços</h1><div>Inteligência financeira por categoria</div></header><main><section><form class="filters" method="get"><input type="hidden" name="kind" value="{{kind}}"><input name="year" value="{{year}}" size="5"><select name="month"><option value="">Todos os meses</option>{% for m in months %}<option value="{{m}}" {% if args.get('month')==m %}selected{% endif %}>{{m}}</option>{% endfor %}</select>{% for k,values in options.items() %}<select name="{{k}}"><option value="">{{labels[k]}}: todos</option>{% for v in values %}<option value="{{v}}" {% if args.get(k)==v %}selected{% endif %}>{{v}}</option>{% endfor %}</select>{% endfor %}<button>Aplicar filtros</button></form><div class="category-tabs"><a class="{{'active' if kind=='product' else ''}}" href="{{url_for('categories',kind='product',**clean)}}">Tipos de resíduos</a><a class="{{'active' if kind=='service' else ''}}" href="{{url_for('categories',kind='service',**clean)}}">Tipos de serviços</a></div><div class="metrics"><article>Receita<div class="big">{{money(total)}}</div></article><article>Categorias<div class="big">{{rows|length}}</div></article><article>Itens<div class="big">{{items}}</div></article></div></section><section><h2>Ranking de {{'resíduos' if kind=='product' else 'serviços'}}</h2><p class="muted">Perspectivas alternativas da mesma receita. Franquias separadas; categorias sem cadastro permanecem identificadas como pendentes de classificação.</p><table><tr><th>Categoria</th><th>Receita</th><th>Participação</th><th>Itens</th><th>Comparativo</th></tr>{% for name,value,n in rows %}<tr><td>{{name}}</td><td>{{money(value)}}</td><td>{{number(value/total*100) if total else '0,00'}}%</td><td>{{n}}</td><td style="width:25%"><div class="category-bar" style="width:{{pct(value)}}%"></div></td></tr>{% endfor %}</table></section></main></body></html>"""
    return render_template_string(template,kind=kind,year=year,args=request.args,clean=args,months=[f"{n:02d}" for n in range(1,13)],options=options,labels=LABELS,rows=rows,total=total,items=sum(r[2] for r in rows),money=money,number=number,pct=lambda v:100*abs(float(v))/peak)

@app.get("/auditoria/cidades")
def unknown_city():
    where,params,year=conditions()
    with engine.connect() as db:
        rows=db.execute(text("SELECT r.billing_id,r.bm_id,r.item_id,r.client,r.service,r.transporter,r.schedule_id,r.collect_id,r.amount"+base_query(where)+" AND COALESCE(TRIM(r.city),'')='' ORDER BY r.amount DESC"),params).all()
    return render_template_string("""<meta charset="utf-8"><h1>Cidades não identificadas</h1><a href="/">Voltar</a><p>{{rows|length}} itens — {{money(total)}}</p><button id="repair">Reprocessar faturamentos sem cidade</button> <span id="progress"></span><pre id="repairlog"></pre><script>const ids={{ ids|tojson }};document.addEventListener("DOMContentLoaded",()=>{document.getElementById("repair").onclick=async()=>{const b=document.getElementById("repair"),p=document.getElementById("progress"),l=document.getElementById("repairlog");b.disabled=true;for(let i=0;i<ids.length;i++){p.textContent=(i+1)+" / "+ids.length;try{const r=await fetch("/auditoria/reprocessar",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({id:ids[i]})});const j=await r.json();l.textContent+=ids[i]+": "+JSON.stringify(j)+String.fromCharCode(10)}catch(e){l.textContent+=ids[i]+": erro de comunicação"+String.fromCharCode(10)}}p.textContent="Concluído. Atualize a página para conferir.";b.disabled=false;}});</script><table border="1" cellpadding="7"><tr>{% for h in ['Faturamento','BM','Item','Cliente','Serviço','Transportador','Agendamento','Coleta','Valor'] %}<th>{{h}}</th>{% endfor %}</tr>{% for r in rows %}<tr>{% for v in r %}<td>{{money(v) if loop.last else v}}</td>{% endfor %}</tr>{% endfor %}</table>""",rows=rows,ids=list(dict.fromkeys(str(r[0]) for r in rows)),money=money,total=sum(r[-1] or 0 for r in rows))

@app.post("/auditoria/reprocessar")
def reprocess_city():
    from sisgr_sync import Client,build
    from sisgr_month import slots
    bid=str((request.get_json(silent=True) or {}).get("id",""))
    if not bid.isdigit():return jsonify(status="erro",motivo="ID inválido"),400
    with slots:
        try:
            with engine.connect() as db:
                if not db.execute(text("SELECT 1 FROM revenue WHERE billing_id=:id AND COALESCE(TRIM(city),'')='' LIMIT 1"),{"id":bid}).scalar():
                    return jsonify(status="ignorado")
            client=Client()
            bill=client.detail("billing",bid)
            rows,audit=build(client,[bill],FIELDS,lambda n,t:None)
            if not rows or audit["issues"] or abs(Decimal(audit["bm_total"])-Decimal(audit["item_total"]))>Decimal("0.01"):
                return jsonify(status="pendente",audit=audit)
            statement=text("INSERT INTO revenue ("+",".join(FIELDS)+") VALUES ("+",".join(":"+f for f in FIELDS)+") ON CONFLICT(item_id) DO UPDATE SET "+",".join(f+"=excluded."+f for f in FIELDS[1:]))
            with engine.begin() as db:
                if engine.dialect.name=="postgresql":
                    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:id))"),{"id":bid})
                for row in rows:
                    row["plate"]=db.execute(text("SELECT plate FROM fleet WHERE vehicle_id=:id"),{"id":row["vehicle_id"]}).scalar() or ""
                db.execute(text("DELETE FROM revenue WHERE billing_id=:id"),{"id":bid})
                db.execute(statement,rows)
            return jsonify(status="gravado",sem_cidade=sum(not r["city"] for r in rows),audit=audit)
        except Exception as exc:
            return jsonify(status="erro",tipo=type(exc).__name__),502

def franchise_summary(bid):
    with engine.connect() as db:
        rows=db.execute(text("SELECT r.bm_id,"+DIMS["plate"]+","+TYPE_SQL+",r.vehicle_id,r.schedule_id,r.unit,r.collected,r.amount,r.item_id,r.service"+base_query("r.billing_id=:id")+" ORDER BY r.bm_id,r.item_id"),{"id":bid}).all()
    groups={}
    total=Decimal(0);allocated=Decimal(0);unlinked=Decimal(0);parts=0
    for bm,plate,kind,vid,sid,unit,volume,amount,item,service in rows:
        if "FRANQUIA" not in (service or "").upper():continue
        amount=amount or Decimal(0)
        total+=amount
        is_part="-rateio-" in item
        parts+=int(is_part)
        linked=bool(vid and plate!="Sem vínculo" and sid)
        if linked:allocated+=amount
        else:unlinked+=amount
        key=(plate if linked else "Sem vínculo",kind if linked else "Não classificado")
        g=groups.setdefault(key,{"plate":key[0],"type":key[1],"amount":Decimal(0),"volumes":{},"schedules":set()})
        g["amount"]+=amount
        if sid:g["schedules"].add((bm,sid))
    for bm,plate,kind,vid,sid,unit,volume,amount,item,service in rows:
        if "FRANQUIA" in (service or "").upper() or not volume:continue
        for g in groups.values():
            if (bm,sid) in g["schedules"] and plate==g["plate"]:
                u=unit or "?"
                g["volumes"][u]=g["volumes"].get(u,Decimal(0))+volume
    detail=[]
    for g in groups.values():
        detail.append({"plate":g["plate"],"type":g["type"],"volume":" / ".join(number(v)+" "+u for u,v in sorted(g["volumes"].items())) or "—","percent":number(g["amount"]*100/total) if total else "—","amount":money(g["amount"])})
    return {"parcelas":parts,"caminhoes":len({g["plate"] for g in groups.values() if g["plate"]!="Sem vínculo"}),"total_rateado":money(allocated),"sem_vinculo":money(unlinked),"total_franquia":money(total),"detail":detail}

@app.get("/auditoria/franquias/detalhe")
def franchise_detail():
    bid=request.args.get("id","")
    if not bid.isdigit():return "ID inválido",400
    result=franchise_summary(bid)
    return render_template_string("""<meta charset="utf-8"><h1>Faturamento {{bid}}</h1><p>{{r.parcelas}} parcelas — {{r.caminhoes}} caminhões — {{r.total_rateado}} vinculados — {{r.sem_vinculo}} sem vínculo</p><p>Total franquia: {{r.total_franquia}}</p><table border="1" cellpadding="7"><tr><th>Placa</th><th>Tipo</th><th>Volume operacional associado</th><th>% receita</th><th>Receita atribuída</th></tr>{% for d in r.detail %}<tr><td>{{d.plate}}</td><td>{{d.type}}</td><td>{{d.volume}}</td><td>{{d.percent}}%</td><td>{{d.amount}}</td></tr>{% endfor %}</table><p>Volume das coletas associadas, não volume adicional da franquia.</p><a href="/auditoria/franquias">Voltar</a>""",bid=bid,r=result)

@app.get("/auditoria/franquias")
def franchise_audit():
    where,params,year=conditions()
    pending=request.args.get("scope","pending")!="all"
    extra=" AND ("+FAMILY_SQL+")='Não classificado'" if pending else ""
    with engine.connect() as db:
        rows=db.execute(text("SELECT r.billing_id,COUNT(*),SUM(r.amount)"+base_query(where)+" AND UPPER(COALESCE(r.service,'')) LIKE '%FRANQUIA%' AND r.item_id NOT LIKE '%-rateio-%' "+extra+" GROUP BY 1 ORDER BY 1"),params).all()
    return render_template_string("""<meta charset="utf-8"><h1>Reprocessamento de franquias</h1><a href="/faturamento-tipo">Voltar</a><form><label>Ano <input name="year" value="{{year}}"></label><label>Mês <input name="month" value="{{month}}" placeholder="01 a 12"></label><select name="scope"><option value="pending" {% if pending %}selected{% endif %}>Somente franquias não classificadas</option><option value="all" {% if not pending %}selected{% endif %}>Todas as franquias antigas</option></select><button>Filtrar</button></form><p>{{ids|length}} faturamentos candidatos — {{money(total)}} em itens de franquia.</p><p>Processamento sequencial. Mantenha esta página aberta. Faturamentos com falhas permanecem intactos.</p><button id="start">Reprocessar franquias</button> <button id="pause">Pausar</button><progress id="bar" max="{{ids|length or 1}}" value="0"></progress><p id="status"></p><form action="/auditoria/franquias/detalhe" target="_blank"><input name="id" placeholder="ID faturamento" required><button>Consultar rateio já gravado</button></form><div id="details"></div><pre id="log" style="white-space:pre-wrap"></pre><script>const ids={{ids|tojson}};let pos=0,run=false,busy=false,ok=0,fail=0;const el=id=>document.getElementById(id);el('pause').onclick=()=>{run=false};el('start').onclick=async()=>{if(busy)return;busy=true;run=true;el('start').disabled=true;while(run&&pos<ids.length){let id=ids[pos];try{let r=await fetch('/auditoria/franquias/reprocessar',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id})}),j=await r.json();if(j.status==='gravado'||j.status==='ignorado')ok++;else fail++;if(j.status==='gravado'){let d=document.createElement('details'),h=document.createElement('summary');h.textContent=id+' — '+j.parcelas+' parcelas — '+j.caminhoes+' caminhões — '+j.total_rateado+' vinculados — '+j.sem_vinculo+' sem vínculo';d.append(h);for(let x of j.detail){let p=document.createElement('p');p.textContent=[x.plate,x.type,x.volume,x.percent+'%',x.amount].join(' | ');d.append(p)}el('details').append(d)}el('log').textContent+=id+' '+j.status+' '+(j.parcelas===undefined?'':j.parcelas+' parcelas — '+j.caminhoes+' caminhões — '+j.total_rateado+' vinculados — '+j.sem_vinculo+' sem vínculo')+' '+(j.status==='pendente'?JSON.stringify(j.audit):j.tipo||'')+'\\n'}catch(e){fail++;el('log').textContent+=id+' '+String(e)+'\\n'}pos++;el('bar').value=pos;el('status').textContent=pos+'/'+ids.length+' | concluídos '+ok+' | falhas '+fail;}busy=false;el('start').disabled=false;};</script>""",ids=[str(r[0]) for r in rows],total=sum(r[2] or 0 for r in rows),money=money,year=year,pending=pending,month=request.args.get("month",""))

@app.post("/auditoria/franquias/reprocessar")
def reprocess_franchise():
    from sisgr_sync import Client,build
    from sisgr_month import slots
    bid=str((request.get_json(silent=True) or {}).get("id",""))
    if not bid.isdigit():return jsonify(status="erro",motivo="ID inválido"),400
    with slots:
        try:
            with engine.connect() as db:
                if not db.execute(text("SELECT 1 FROM revenue WHERE billing_id=:id AND UPPER(COALESCE(service,'')) LIKE '%FRANQUIA%' AND item_id NOT LIKE '%-rateio-%' LIMIT 1"),{"id":bid}).scalar():
                    return jsonify(status="ignorado")
            client=Client()
            bill=client.detail("billing",bid)
            rows,audit=build(client,[bill],FIELDS,lambda n,t:None)
            if not rows or audit["issues"] or abs(Decimal(audit["bm_total"])-Decimal(audit["item_total"]))>Decimal("0.01"):
                return jsonify(status="pendente",audit=audit)
            statement=text("INSERT INTO revenue ("+",".join(FIELDS)+") VALUES ("+",".join(":"+f for f in FIELDS)+") ON CONFLICT(item_id) DO UPDATE SET "+",".join(f+"=excluded."+f for f in FIELDS[1:]))
            with engine.begin() as db:
                if engine.dialect.name=="postgresql":
                    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:id))"),{"id":bid})
                for row in rows:
                    row["plate"]=db.execute(text("SELECT plate FROM fleet WHERE vehicle_id=:id"),{"id":row["vehicle_id"]}).scalar() or ""
                db.execute(text("DELETE FROM revenue WHERE billing_id=:id"),{"id":bid})
                db.execute(statement,rows)
            return jsonify(status="gravado",**franchise_summary(bid),audit=audit)
        except Exception as exc:
            return jsonify(status="erro",tipo=type(exc).__name__),502

@app.get("/geografia")
def geografia():
    return Response((ROOT/"data"/"geografia.json").read_text(encoding="utf-8"),mimetype="application/json")

@app.get("/sisgr/diagnostico")
def sisgr_diagnostico():
    from sisgr_probe import probe
    return jsonify(probe())

@app.get("/sisgr/filtros")
def sisgr_filtros():
    from sisgr_probe import test_filters
    return jsonify(test_filters())

@app.post("/sisgr/piloto")
def sisgr_piloto():
    from sisgr_sync import Client,build
    try:
        client=Client()
        bill=client.detail("billing",105595)
        rows,audit=build(client,[bill],FIELDS,lambda n,total:None)
        with engine.connect() as db:
            for row in rows:
                plate=db.execute(text("SELECT plate FROM fleet WHERE vehicle_id=:id"),{"id":row["vehicle_id"]}).scalar()
                row["plate"]=plate or ""
        if request.form.get("save")=="1":
            if audit["issues"] or not rows or Decimal(audit["bm_total"])!=Decimal(audit["item_total"]):
                return jsonify(audit=audit,status="Gravação bloqueada pela auditoria"),409
            statement=text("INSERT INTO revenue ("+",".join(FIELDS)+") VALUES ("+",".join(":"+f for f in FIELDS)+") ON CONFLICT(item_id) DO UPDATE SET "+",".join(f+"=excluded."+f for f in FIELDS[1:]))
            with engine.begin() as db:
                db.execute(text("DELETE FROM revenue WHERE billing_id=:id"),{"id":"105595"})
                db.execute(statement,rows)
            return redirect("/?year=2026&month=11")
        return jsonify(audit=audit,rows=rows,mode="preview; nenhum dado gravado")
    except Exception as exc:
        return jsonify(status="erro",tipo=type(exc).__name__,http=getattr(exc,"code",None)),502

@app.get("/sisgr/anual")
def annual_page():
    from sisgr_annual import setup
    setup(engine)
    with engine.connect() as db:
        rows=db.execute(text("SELECT month,pos,total,saved,existing,pending,status FROM efi_annual ORDER BY month")).all()
        active=db.execute(text("SELECT active FROM efi_annual_control WHERE id=1")).scalar()
    return render_template_string("""<meta charset="utf-8"><meta http-equiv="refresh" content="15"><h1>Carga anual 2026 — segundo plano</h1><a href="/">Dashboard</a> | <a href="/sisgr/mensal">Importação mensal</a><p>{{'Ativada' if active else 'Pausada'}}</p><form method="post"><button name="action" value="start">Iniciar / retomar 2026</button> <button name="action" value="pause">Pausar</button></form><table border="1" cellpadding="8"><tr><th>Mês</th><th>Posição</th><th>Total</th><th>Gravados</th><th>Existentes</th><th>Pendências</th><th>Status</th></tr>{% for row in rows %}<tr>{% for v in row %}<td>{{v}}</td>{% endfor %}</tr>{% endfor %}</table><p><a href="/sisgr/anual/pendencias">Consultar pendências</a></p><p>Atualização automática a cada 15 segundos. Pode fechar a página. Não execute importação manual simultaneamente.</p>""",rows=rows,active=active)

@app.post("/sisgr/anual")
def annual_action():
    from sisgr_annual import start,pause,setup
    setup(engine)
    if request.form.get("action")=="start":start(engine)
    elif request.form.get("action")=="pause":pause(engine)
    return redirect("/sisgr/anual")

@app.get("/sisgr/anual/pendencias")
def annual_errors():
    from sisgr_annual import setup
    setup(engine)
    with engine.connect() as db:
        rows=db.execute(text("SELECT month,pos,detail FROM efi_annual_errors ORDER BY month,pos")).all()
    return jsonify([dict(r._mapping) for r in rows])

@app.get("/sisgr/mensal")
def monthly_page():
    return render_template_string("""<meta charset="utf-8"><h1>Importação mensal SISGR</h1><p><a href="/sisgr/anual">Carga anual 2026 em segundo plano</a></p><a href="/">Voltar ao dashboard</a><p>Importação experimental em lotes de 1 faturamento. Pendências não são gravadas.</p><form method="post"><label>Mês <input type="month" name="month" value="2026-11" required></label><label>Posição inicial <input type="number" name="offset" min="0" value="0" required></label><button>Importar lote</button></form><hr><label>Velocidade <select id="workers"><option value="1">Econômico</option><option value="3">Equilibrado</option><option value="5">Rápido</option><option value="10">Turbo — 10</option></select></label> <label>Modo <select id="mode"><option value="missing">Somente ausentes</option><option value="full">Completo — reprocessar</option></select></label> <button id="start">Iniciar importação automática</button> <button id="pause">Pausar</button><p id="progress"></p><progress id="bar" value="0" max="1"></progress><pre id="issues" style="white-space:pre-wrap"></pre><script src="/static/month-sync.js?v=08"></script>""")

@app.post("/sisgr/lote")
def monthly_batch_api():
    from sisgr_month import run_batch
    try:
        month=request.form["month"]
        offset=int(request.form.get("offset",0))
        if len(month)!=7 or not month.startswith("2026-") or offset<0:raise ValueError()
        return jsonify(run_batch(engine,FIELDS,month,offset,mode=request.form.get("mode","full")))
    except Exception as exc:
        return jsonify(status="erro",tipo=type(exc).__name__,http=getattr(exc,"code",None)),502

@app.post("/sisgr/mensal")
def monthly_import():
    from sisgr_month import run_batch
    try:
        month=request.form["month"]
        if len(month)!=7 or not month.startswith("2026-"):raise ValueError()
        offset=int(request.form.get("offset",0))
        if offset<0:raise ValueError()
        result=run_batch(engine,FIELDS,month,offset)
        return render_template_string("""<meta charset="utf-8"><h1>Resultado do lote</h1><p>Posição {{r.next}} de {{r.total}} faturamentos listados</p><pre style="white-space:pre-wrap">{{r.results|tojson(indent=2)}}</pre>{% if r.next<r.total %}<form method="post"><input type="hidden" name="month" value="{{month}}"><input type="hidden" name="offset" value="{{r.next}}"><button>Importar próximo lote</button></form>{% endif %}<a href="/">Voltar ao dashboard</a>""",r=result,month=month)
    except Exception as exc:
        return jsonify(status="erro",tipo=type(exc).__name__,http=getattr(exc,"code",None)),502

@app.get("/health")
def health():
    with engine.connect() as db:
        db.execute(text("SELECT 1"))
    return jsonify(status="ok", service="EFI")

@app.get("/fleet")
def fleet():
    with engine.connect() as db:
        rows = db.execute(text("SELECT vehicle_id,plate,vehicle_type FROM fleet ORDER BY plate,vehicle_id")).all()
    return render_template_string("""<meta charset="utf-8"><h1>Frota Ecosupply</h1>
    <a href="/">Voltar ao painel</a><p>{{rows|length}} registros SISGR</p>
    <table border="1" cellpadding="8"><tr><th>ID SISGR</th><th>Placa</th><th>Tipo</th></tr>
    {% for id,plate,kind in rows %}<tr><td>{{id}}</td><td>{{plate}}</td><td>{{kind}}</td></tr>{% endfor %}</table>""",rows=rows)

@app.post("/import/revenue")
def import_revenue():
    file = request.files.get("file")
    if not file:
        return "Arquivo CSV obrigatório", 400
    try:
        reader = csv.DictReader(io.StringIO(file.read().decode("utf-8-sig")))
        if not reader.fieldnames or not {"item_id","billing_id","billing_date","amount"}.issubset(reader.fieldnames):
            raise ValueError("Cabeçalhos obrigatórios: item_id,billing_id,billing_date,amount")
        statement = text("INSERT INTO revenue ("+",".join(FIELDS)+") VALUES ("+
                         ",".join(":"+name for name in FIELDS)+") ON CONFLICT(item_id) DO UPDATE SET "+
                         ",".join(name+"=excluded."+name for name in FIELDS[1:]))
        with engine.begin() as db:
            for number, row in enumerate(reader, start=2):
                values = {field:(row.get(field) or "").strip() for field in FIELDS}
                if not values["item_id"] or not values["billing_id"]:
                    raise ValueError("IDs obrigatórios ausentes na linha "+str(number))
                date.fromisoformat(values["billing_date"])
                if values["attendance_end"]:
                    values["operation_date"] = values["attendance_end"][:10]
                if values["operation_date"]:
                    date.fromisoformat(values["operation_date"])
                values["plate"] = norm_plate(values["plate"])
                for field in NUMERIC:
                    try:
                        values[field] = str(Decimal(values[field] or "0"))
                    except InvalidOperation:
                        raise ValueError("Número inválido na linha "+str(number)+": "+field)
                db.execute(statement, values)
    except (ValueError, UnicodeDecodeError, csv.Error, KeyError) as exc:
        return "Importação rejeitada: "+str(exc), 400
    return redirect("/")

@app.get("/export")
def export_csv():
    where,params,_ = conditions()
    result = io.StringIO()
    writer = csv.writer(result)
    writer.writerow(FIELDS+["vehicle_type","region"])
    with engine.connect() as db:
        columns = ",".join("r."+field for field in FIELDS)
        rows = db.execute(text("SELECT "+columns+","+DIMS["vehicle_type"]+","+DIMS["region"]+
                               base_query(where)+" ORDER BY r.billing_date,r.item_id"),params)
        writer.writerows(rows)
    return Response("\ufeff"+result.getvalue(),mimetype="text/csv",
                    headers={"Content-Disposition":"attachment; filename=efi-faturamento.csv"})

from route_costs import register as register_route_costs
register_route_costs(app, engine, ROOT, HTML, money)

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "8000")))
