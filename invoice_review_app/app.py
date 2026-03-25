import os
import sys
import json
from pathlib import Path
from flask import Flask, jsonify, request, send_from_directory

from flask_cors import CORS

# App Directory
BASE_DIR = Path(__file__).parent
sys.path.append(str(BASE_DIR))

try:
    from odoo_autocategorize import OdooConnection, ClassificationEngine, DEFAULT_CMV_CODE
except ImportError as e:
    print(f"Error importing from odoo_autocategorize: {e}")
    sys.exit(1)

app = Flask(__name__, static_folder='static', static_url_path='')
CORS(app) # Enable CORS for all routes, allowing external frontends to connect

# Configuration
CONFIG_FILE = BASE_DIR / "odoo_config.json"
ENV = "production"  # Running on Live Odoo

# Global instances
odoo = None
engine = None
config = {}

# Cache for heavy data
_accounts_cache = None
_analytic_cache = None
_analytic_plans_cache = None

def get_odoo_connection():
    """Lazily initialize the Odoo connection."""
    global odoo, engine, config
    
    if odoo is not None:
        try:
            # Quick health check
            odoo.execute("res.users", "read", [odoo.uid], {"fields": ["id"]})
            return odoo, engine
        except Exception:
            print("🔄 Odoo session expired, reconnecting...")
            odoo = None
            
    if not CONFIG_FILE.exists():
        raise FileNotFoundError(f"Config file not found: {CONFIG_FILE}")
        
    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        config = json.load(f)
        
    env_config = config["environments"].get(ENV)
    if not env_config:
        raise ValueError(f"Environment '{ENV}' not found in config")
        
    odoo_conn = OdooConnection(
        url=env_config["url"],
        db=env_config["db"],
        username=env_config["username"],
        password=env_config["password"],
    )
    
    if not odoo_conn.connect():
        raise ConnectionError("Failed to connect to Odoo")
        
    odoo = odoo_conn
    engine = ClassificationEngine(config)
    
    # Try to load real rules from Odoo parameter for cloud persistency
    try:
        saved_rules_json = odoo.execute("ir.config_parameter", "get_param", ["invoice_bot.classification_rules"])
        if saved_rules_json:
            saved_rules = json.loads(saved_rules_json)
            engine.rules = saved_rules
            engine._build_index()
            print("☁️ Loaded AI classification rules natively from Odoo")
    except Exception as e:
        print(f"Notes: Could not load override AI rules from Odoo: {e}")
        
    return odoo, engine

# ── API ENDPOINTS ───────────────────────────────────────────────────

@app.route("/")
def index():
    return send_from_directory('static', 'index.html')

@app.route("/api/accounts")
def list_accounts():
    """Return ALL accounts from Odoo (no limit). Cached after first fetch."""
    global _accounts_cache
    try:
        local_odoo, _ = get_odoo_connection()
        
        refresh = request.args.get("refresh", "false") == "true"
        if _accounts_cache and not refresh:
            return jsonify({"status": "success", "data": _accounts_cache})
        
        # Fetch ALL accounts from Odoo — no domain filter, no limit
        accounts = local_odoo.execute("account.account", "search_read", [[]], {
            "fields": ["id", "code", "name", "account_type"],
            "order": "code asc"
        })
        
        # Format for frontend
        formatted = []
        for acc in accounts:
            # Build a human-readable type label
            acc_type = acc.get("account_type", "") or ""
            type_label = _get_account_type_label(acc_type)
            
            formatted.append({
                "id": acc["id"],
                "code": acc["code"],
                "name": acc["name"],
                "type": acc_type,
                "type_label": type_label
            })
        
        _accounts_cache = formatted
        print(f"📋 [API] Loaded {len(formatted)} accounting accounts for the frontend")
        
        return jsonify({"status": "success", "data": formatted})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


def _get_account_type_label(acc_type: str) -> str:
    """Map Odoo account_type to a readable Spanish label."""
    type_map = {
        "asset_receivable": "Cuentas por Cobrar",
        "asset_cash": "Efectivo y Banco",
        "asset_current": "Activo Corriente",
        "asset_non_current": "Activo No Corriente",
        "asset_prepayments": "Pagos Anticipados",
        "asset_fixed": "Activo Fijo",
        "liability_payable": "Cuentas por Pagar",
        "liability_credit_card": "Tarjeta de Crédito",
        "liability_current": "Pasivo Corriente",
        "liability_non_current": "Pasivo No Corriente",
        "equity": "Capital",
        "equity_unaffected": "Resultados No Asignados",
        "income": "Ingresos",
        "income_other": "Otros Ingresos",
        "expense": "Gastos",
        "expense_depreciation": "Depreciación",
        "expense_direct_cost": "Costo Directo",
        "off_balance": "Fuera de Balance",
    }
    return type_map.get(acc_type, acc_type or "Sin Tipo")


@app.route("/api/accounts", methods=["POST"])
def create_account():
    """Create a new account in Odoo."""
    try:
        data = request.json
        code = data.get("code", "").strip()
        name = data.get("name", "").strip()
        account_type = data.get("account_type", "expense")
        
        if not code or not name:
            return jsonify({"status": "error", "message": "Código y Nombre son requeridos"}), 400
            
        local_odoo, _ = get_odoo_connection()
        
        # Check if code already exists
        existing = local_odoo.execute("account.account", "search_read", 
            [[[  "code", "=", code]]], {"fields": ["id"], "limit": 1})
        if existing:
            return jsonify({"status": "error", "message": f"Ya existe una cuenta con el código {code}"}), 409
        
        new_id = local_odoo.execute("account.account", "create", [{
            "code": code,
            "name": name,
            "account_type": account_type,
        }])
        
        # Invalidate cache
        global _accounts_cache
        _accounts_cache = None
        
        return jsonify({"status": "success", "data": {
            "id": new_id, "code": code, "name": name,
            "message": f"✅ Cuenta '{code} {name}' creada exitosamente en Odoo"
        }})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route("/api/bills")
def list_bills():
    """List pending draft bills."""
    try:
        local_odoo, _ = get_odoo_connection()
        
        domain = [["move_type", "=", "in_invoice"], ["state", "=", "draft"]]
        kwargs = {
            "fields": ["id", "name", "partner_id", "invoice_line_ids", "amount_total", "ref", "invoice_date"],
            "order": "id desc"
        }
        
        bills = local_odoo.execute("account.move", "search_read", [domain], kwargs)
        
        from datetime import datetime
        today = datetime.now()
        
        # Optimize classification check: Find all bills that STILL have a line with the CMV account
        bill_ids = [b["id"] for b in bills]
        unclassified_bill_ids = set()
        if bill_ids:
            try:
                unclassified_lines = local_odoo.execute("account.move.line", "search_read", 
                    [[("move_id", "in", bill_ids), ("account_id.code", "=", DEFAULT_CMV_CODE)]], 
                    {"fields": ["move_id"]}
                )
                unclassified_bill_ids = {line["move_id"][0] for line in unclassified_lines if line.get("move_id")}
            except Exception:
                pass
                
        # Format the response
        formatted_bills = []
        for bill in bills:
            invoice_date_str = bill.get("invoice_date")
            days_ago = 0
            priority = "Media"
            priority_reason = ""
            partner_lower = (bill["partner_id"][1] if bill["partner_id"] else "").lower()
            
            # Heuristics for critical vs non-critical
            high_priority_keywords = ["cnfl", "ice ", "coopelesca", "aya ", "acueductos", "tigo", "telecable", "claro", "kolbi", "alquiler", "renta", "arrendamiento", "municipalidad"]
            low_priority_keywords = ["mcdonald", "burger", "kfc", "subway", "pizza", "taco", "dunkin", "soda", "restaurante", "comida"]
            
            is_high_service = any(k in partner_lower for k in high_priority_keywords)
            is_low_service = any(k in partner_lower for k in low_priority_keywords)
            
            if is_high_service:
                priority = "Alta"
                priority_reason = "Servicio Indispensable"
            elif is_low_service:
                priority = "Baja"
                priority_reason = "Alimentación / Casual"
            
            if invoice_date_str:
                try:
                    invoice_date = datetime.strptime(invoice_date_str, "%Y-%m-%d")
                    days_ago = (today - invoice_date).days
                    
                    if days_ago > 30:
                        priority = "Alta"
                        priority_reason = "+30 Días de Atraso"
                    elif days_ago > 15 and priority != "Alta":
                        priority = "Media"
                        if not priority_reason or priority_reason == "Alimentación / Casual":
                            priority_reason = "+15 Días"
                except Exception:
                    pass
                    
            if priority == "Media" and not priority_reason:
                priority_reason = "Estándar"
                    
            formatted_bills.append({
                "id": bill["id"],
                "partner": bill["partner_id"][1] if bill["partner_id"] else "Sin proveedor",
                "total": bill["amount_total"],
                "ref": bill.get("ref") or "",
                "date": invoice_date_str or "",
                "days_ago": days_ago,
                "priority": priority,
                "priority_reason": priority_reason,
                "line_count": len(bill.get("invoice_line_ids", [])),
                "fully_classified": bill["id"] not in unclassified_bill_ids
            })
            
        return jsonify({"status": "success", "data": formatted_bills})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route("/api/bills/<int:bill_id>")
def get_bill(bill_id):
    """Get full details of a specific bill, including AI classification for lines."""
    try:
        local_odoo, local_engine = get_odoo_connection()
        
        # Get bill info
        bills = local_odoo.execute("account.move", "search_read", [[[  "id", "=", bill_id]]], {
            "fields": ["id", "name", "partner_id", "invoice_line_ids", "amount_total", "ref", "invoice_date"]
        })
        
        if not bills:
            return jsonify({"status": "error", "message": "Bill not found"}), 404
            
        bill = bills[0]
        partner_name = bill["partner_id"][1] if bill["partner_id"] else "Sin proveedor"
        line_ids = bill.get("invoice_line_ids", [])
        
        response_data = {
            "id": bill["id"],
            "partner": partner_name,
            "total": bill["amount_total"],
            "ref": bill.get("ref") or "",
            "date": bill.get("invoice_date") or "",
            "lines": []
        }
        
        if line_ids:
            # Fetch line details
            lines = local_odoo.execute(
                "account.move.line", "read", [line_ids],
                {"fields": ["id", "name", "product_id", "account_id", "display_type",
                             "quantity", "price_unit", "price_subtotal", "analytic_distribution"]}
            )
            
            for line in lines:
                # Skip non-product lines
                if line.get("display_type") not in ("product", False):
                    continue
                if line.get("display_type") is False:
                    continue
                    
                line_name = line.get("name", "") or ""
                current_account = line.get("account_id", [None, ""])[1] if line.get("account_id") else ""
                current_account_id = line.get("account_id", [None])[0] if line.get("account_id") else None
                
                status_enum = "PENDING"
                ai_suggestion = None
                
                # Check if already categorized
                if current_account and DEFAULT_CMV_CODE not in current_account:
                    status_enum = "ALREADY_SET"
                else:
                    # Classify
                    result = local_engine.classify(line_name, partner_name)
                    if result:
                        status_enum = "CLASSIFIED"
                        ai_suggestion = {
                            "account_id": result["account_id"],
                            "account_code": result["account_code"],
                            "account_name": result["account_name"],
                            "keyword": result["matched_keyword"],
                            "match_source": result["match_source"]
                        }
                    else:
                        status_enum = "NO_MATCH"
                        
                # Extract analytic distribution using cache (no extra RPC calls)
                analytic_ids = []
                dist = line.get("analytic_distribution")
                if dist and isinstance(dist, dict):
                    for ana_id_str, percentage in dist.items():
                        try:
                            aid = int(ana_id_str)
                            # Look up from cache instead of making XML-RPC call
                            if _analytic_cache:
                                cached = next((a for a in _analytic_cache if a["id"] == aid), None)
                                if cached:
                                    analytic_ids.append({
                                        "id": aid,
                                        "name": cached["name"],
                                        "percentage": percentage
                                    })
                                else:
                                    analytic_ids.append({"id": aid, "name": f"ID:{aid}", "percentage": percentage})
                            else:
                                analytic_ids.append({"id": aid, "name": f"ID:{aid}", "percentage": percentage})
                        except (ValueError, TypeError):
                            pass

                response_data["lines"].append({
                    "id": line["id"],
                    "name": line_name,
                    "quantity": line.get("quantity", 0),
                    "price_subtotal": line.get("price_subtotal", 0),
                    "current_account": current_account,
                    "current_account_id": current_account_id,
                    "analytic_distribution": analytic_ids,
                    "status": status_enum,
                    "ai_suggestion": ai_suggestion
                })
                
        return jsonify({"status": "success", "data": response_data})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


@app.route("/api/analytic-accounts")
def list_analytic_accounts():
    """Return ALL analytic accounts from Odoo. No limit. Cached."""
    global _analytic_cache
    try:
        local_odoo, _ = get_odoo_connection()
        
        refresh = request.args.get("refresh", "false") == "true"
        if _analytic_cache and not refresh:
            return jsonify({"status": "success", "data": _analytic_cache})
        
        # Fetch ALL — no limit
        accounts = local_odoo.execute("account.analytic.account", "search_read", [[]], {
            "fields": ["id", "name", "plan_id", "balance", "debit"],
            "order": "name asc"
        })
        
        formatted = []
        for acc in accounts:
            plan_name = acc["plan_id"][1] if acc.get("plan_id") else "Sin Plan"
            formatted.append({
                "id": acc["id"],
                "name": acc["name"],
                "plan_id": acc["plan_id"][0] if acc.get("plan_id") else None,
                "plan_name": plan_name,
                "balance": acc.get("balance", 0),
                "debit": acc.get("debit", 0)  # Representa los gastos totales
            })
        
        _analytic_cache = formatted
        print(f"📊 [API] Loaded {len(formatted)} analytic accounts for the frontend")
        
        return jsonify({"status": "success", "data": formatted})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route("/api/analytic-plans")
def list_analytic_plans():
    """Fetch analytic plans for account creation."""
    global _analytic_plans_cache
    try:
        local_odoo, _ = get_odoo_connection()
        
        if _analytic_plans_cache:
            return jsonify({"status": "success", "data": _analytic_plans_cache})
        
        plans = local_odoo.execute("account.analytic.plan", "search_read", [[]], {
            "fields": ["id", "name"]
        })
        _analytic_plans_cache = plans
        return jsonify({"status": "success", "data": plans})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route("/api/analytic-accounts", methods=["POST"])
def create_analytic_account():
    """Create a new analytic account on the fly."""
    try:
        data = request.json
        name = data.get("name", "").strip()
        plan_id = data.get("plan_id")
        
        if not name or not plan_id:
            return jsonify({"status": "error", "message": "Nombre y Plan son requeridos"}), 400
            
        local_odoo, _ = get_odoo_connection()
        new_id = local_odoo.execute("account.analytic.account", "create", [{
            "name": name,
            "plan_id": int(plan_id)
        }])
        
        # Invalidate cache
        global _analytic_cache
        _analytic_cache = None
        
        return jsonify({"status": "success", "data": {
            "id": new_id, "name": name,
            "message": f"✅ Cuenta analítica '{name}' creada exitosamente en Odoo"
        }})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


@app.route("/api/lines/<int:line_id>", methods=["PATCH"])
def update_line(line_id):
    """Update a line's account_id and analytic_distribution in Odoo."""
    try:
        data = request.json
        new_account_id = data.get("account_id")
        analytic_id_1 = data.get("analytic_id_1")
        analytic_id_2 = data.get("analytic_id_2")
        account_code = data.get("account_code", "")
        account_name = data.get("account_name", "")
        
        if not new_account_id:
            return jsonify({"status": "error", "message": "account_id is required"}), 400
            
        local_odoo, local_engine = get_odoo_connection()
        
        # 1. Fetch line details to get the name for learning
        lines = local_odoo.execute("account.move.line", "read", [[line_id]], {"fields": ["name"]})
        if not lines:
            return jsonify({"status": "error", "message": "Line not found"}), 404
        line_name = lines[0].get("name", "")

        # 2. Prepare update data
        vals = {"account_id": int(new_account_id)}
        
        distribution = {}
        if analytic_id_1:
            distribution[str(analytic_id_1)] = 100.0
        if analytic_id_2:
            distribution[str(analytic_id_2)] = 100.0
            
        if distribution:
            vals["analytic_distribution"] = distribution
        else:
            vals["analytic_distribution"] = False

        # 3. Apply update to Odoo
        success = local_odoo.execute("account.move.line", "write", [[line_id], vals])
        
        if success:
            # 4. SELF-LEARNING: Pass account info for new rule creation
            local_engine.learn(line_name, int(new_account_id), CONFIG_FILE,
                             account_code=account_code, account_name=account_name, odoo_conn=local_odoo)
            return jsonify({"status": "success", "message": "Line updated and AI learned!"})
        else:
            return jsonify({"status": "error", "message": "Odoo rejected the update"}), 400
            
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route("/api/bills/<int:bill_id>/approve-all", methods=["POST"])
def approve_all(bill_id):
    """Approve ALL lines for a bill — not just AI-classified ones."""
    try:
        lines_data = request.json.get("lines", [])
        if not lines_data:
            return jsonify({"status": "error", "message": "lines data is required"}), 400
            
        local_odoo, local_engine = get_odoo_connection()
        
        updated_count = 0
        errors = []
        
        for line in lines_data:
            line_id = line.get("id")
            account_id = line.get("account_id")
            analytic_id_1 = line.get("analytic_id_1")
            analytic_id_2 = line.get("analytic_id_2")
            
            if line_id and account_id:
                try:
                    # Fetch name for learning
                    l_info = local_odoo.execute("account.move.line", "read", [[line_id]], {"fields": ["name"]})
                    l_name = l_info[0].get("name", "") if l_info else ""
                    vals = {"account_id": int(account_id)}
                    
                    distribution = {}
                    if analytic_id_1:
                        distribution[str(analytic_id_1)] = 100.0
                    if analytic_id_2:
                        distribution[str(analytic_id_2)] = 100.0
                        
                    if distribution:
                        vals["analytic_distribution"] = distribution
                    else:
                        vals["analytic_distribution"] = False
                        
                    success = local_odoo.execute(
                        "account.move.line", "write",
                        [[line_id], vals]
                    )
                    if success:
                        updated_count += 1
                        acc_code = line.get("account_code", "")
                        acc_name = line.get("account_name", "")
                        local_engine.learn(l_name, int(account_id), CONFIG_FILE,
                                         account_code=acc_code, account_name=acc_name, odoo_conn=local_odoo)
                    else:
                        errors.append(f"Failed to update line {line_id}")
                except Exception as e:
                    errors.append(f"Error updating line {line_id}: {str(e)}")
                    
        return jsonify({
            "status": "success", 
            "data": {
                "updated_count": updated_count,
                "errors": errors
            }
        })
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

if __name__ == "__main__":
    print("🚀 Starting Odoo Invoice Review Backend...")
    try:
        get_odoo_connection() # Test connection on startup
        app.run(debug=True, port=5000, host='0.0.0.0')
    except Exception as e:
        print(f"❌ Failed to start: {e}")
