#!/usr/bin/env python3
"""
Odoo Invoice Auto-Categorization Bot
=====================================
Automatically assigns expense accounts to draft vendor bill lines
in Odoo using keyword-based classification via XML-RPC API.

Usage:
    python odoo_autocategorize.py --env staging --dry-run --limit 5
    python odoo_autocategorize.py --env staging --bill-id 132627
    python odoo_autocategorize.py --env staging --limit 20
"""

import xmlrpc.client
import json
import argparse
import csv
import os
import sys
from datetime import datetime
from pathlib import Path

# ── Constants ──────────────────────────────────────────────────────────
SCRIPT_DIR = Path(__file__).parent
CONFIG_FILE = SCRIPT_DIR / "odoo_config.json"
DEFAULT_CMV_CODE = "5.01.001.001"  # Default account that lines arrive with


# ── Odoo Connection ───────────────────────────────────────────────────
class OdooConnection:
    """Manages XML-RPC connection to Odoo."""

    def __init__(self, url: str, db: str, username: str, password: str):
        self.url = url
        self.db = db
        self.username = username
        self.password = password
        self.uid = None
        self.models = None

    def connect(self) -> bool:
        """Authenticate and return True if successful."""
        try:
            common = xmlrpc.client.ServerProxy(f"{self.url}/xmlrpc/2/common")
            self.uid = common.authenticate(self.db, self.username, self.password, {})
            if not self.uid:
                print("❌ Authentication failed. Check credentials.")
                return False
            self.models = xmlrpc.client.ServerProxy(f"{self.url}/xmlrpc/2/object")
            print(f"✅ Connected to {self.url} (db: {self.db}, uid: {self.uid})")
            return True
        except Exception as e:
            print(f"❌ Connection error: {e}")
            return False

    def execute(self, model: str, method: str, *args, **kwargs):
        """Execute an Odoo model method."""
        return self.models.execute_kw(
            self.db, self.uid, self.password, model, method, *args, **kwargs
        )


# ── Classification Engine ─────────────────────────────────────────────
class ClassificationEngine:
    """Classifies invoice line descriptions into expense accounts."""

    def __init__(self, config: dict):
        self.rules = config.get("classification_rules", [])
        self.provider_rules = config.get("provider_rules", [])
        self._build_index()

    def _build_index(self):
        """Pre-process rules for fast lookup."""
        # Sort rules by keyword length (longest first) for greedy matching
        self._indexed_rules = []
        for rule in self.rules:
            for keyword in rule["keywords"]:
                self._indexed_rules.append({
                    "keyword": keyword.lower(),
                    "account_id": rule["account_id"],
                    "account_code": rule["account_code"],
                    "account_name": rule["account_name"],
                })
        # Sort by keyword length descending (longer = more specific = higher priority)
        self._indexed_rules.sort(key=lambda r: len(r["keyword"]), reverse=True)

        # Provider index
        self._provider_index = []
        for rule in self.provider_rules:
            for kw in rule.get("provider_keywords", []):
                self._provider_index.append({
                    "keyword": kw.lower(),
                    "account_id": rule["account_id"],
                    "account_code": rule["account_code"],
                    "account_name": rule["account_name"],
                })

    def learn(self, line_name: str, account_id: int, config_path: Path, account_code: str = "", account_name: str = "", odoo_conn=None):
        """
        Learn a new keyword for a specific account.
        If the account doesn't have a rule yet, creates one.
        Updates the internal state AND the config file (and optionally Odoo).
        """
        if not line_name or not account_id:
            return False

        keyword = line_name.lower().strip()
        if len(keyword) < 3:
            return False  # Too short to be a useful keyword
        
        # 1. Try to find existing rule for this account
        found_rule = False
        for rule in self.rules:
            if rule["account_id"] == account_id:
                found_rule = True
                if keyword not in [k.lower() for k in rule["keywords"]]:
                    rule["keywords"].append(keyword)
                break
        
        # 2. If no rule exists for this account, CREATE a new one
        if not found_rule:
            new_rule = {
                "keywords": [keyword],
                "account_code": account_code or "unknown",
                "account_name": account_name or "Learned Account",
                "account_id": account_id
            }
            self.rules.append(new_rule)
            print(f"🧠 AI learned NEW rule: '{keyword}' → {account_code} {account_name}")

        # 3. Re-build index so the change is immediate in memory
        self._build_index()

        # 4. Save to cloud persistency (Odoo) if available (Crucial for Netlify)
        if odoo_conn:
            try:
                import json
                odoo_conn.execute("ir.config_parameter", "set_param", ["invoice_bot.classification_rules", json.dumps(self.rules, ensure_ascii=False)])
                print("☁️ AI rules synced to Odoo ir.config_parameter")
            except Exception as e:
                print(f"Warnings: Could not sync to Odoo DB: {e}")

        # 5. Local file fallback for local development
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                full_config = json.load(f)
            
            full_config["classification_rules"] = self.rules
            
            with open(config_path, "w", encoding="utf-8") as f:
                json.dump(full_config, f, indent=4, ensure_ascii=False)
            
            return True
        except Exception as e:
            print(f"Error saving learned keyword locally: {e}")
            return False

    def classify(self, line_name: str, provider_name: str = "") -> dict | None:
        """
        Classify a line based on its description and optionally the provider.
        Returns dict with account_id, account_code, account_name or None if no match.
        """
        name_lower = line_name.lower() if line_name else ""

        # 1. Try line name keywords (most specific first)
        for rule in self._indexed_rules:
            if rule["keyword"] in name_lower:
                return {
                    "account_id": rule["account_id"],
                    "account_code": rule["account_code"],
                    "account_name": rule["account_name"],
                    "matched_keyword": rule["keyword"],
                    "match_source": "line_name",
                }

        # 2. Fallback: try provider-based rules
        provider_lower = provider_name.lower() if provider_name else ""
        if provider_lower:
            for rule in self._provider_index:
                if rule["keyword"] in provider_lower:
                    return {
                        "account_id": rule["account_id"],
                        "account_code": rule["account_code"],
                        "account_name": rule["account_name"],
                        "matched_keyword": rule["keyword"],
                        "match_source": "provider",
                    }

        return None


# ── Bill Processor ─────────────────────────────────────────────────────
class BillProcessor:
    """Fetches, classifies, and updates vendor bill lines."""

    def __init__(self, odoo: OdooConnection, engine: ClassificationEngine, dry_run: bool = True):
        self.odoo = odoo
        self.engine = engine
        self.dry_run = dry_run
        self.results = []  # Stores classification results for reporting

    def fetch_draft_bills(self, limit: int = None, bill_id: int = None) -> list:
        """Fetch draft vendor bills."""
        domain = [["move_type", "=", "in_invoice"], ["state", "=", "draft"]]
        if bill_id:
            domain.append(["id", "=", bill_id])

        kwargs = {
            "fields": ["id", "name", "partner_id", "invoice_line_ids", "amount_total", "ref"],
            "order": "id desc",
        }
        if limit and not bill_id:
            kwargs["limit"] = limit

        bills = self.odoo.execute("account.move", "search_read", [domain], kwargs)
        return bills

    def process_bill(self, bill: dict) -> dict:
        """Process a single bill: classify all its lines."""
        partner_name = bill["partner_id"][1] if bill["partner_id"] else "Sin proveedor"
        bill_ref = bill.get("ref", "") or ""
        bill_summary = {
            "bill_id": bill["id"],
            "partner": partner_name,
            "total": bill["amount_total"],
            "ref": bill_ref,
            "lines_classified": 0,
            "lines_skipped": 0,
            "lines_no_match": 0,
            "lines_already_set": 0,
            "line_details": [],
        }

        line_ids = bill.get("invoice_line_ids", [])
        if not line_ids:
            return bill_summary

        # Fetch line details
        lines = self.odoo.execute(
            "account.move.line", "read", [line_ids],
            {"fields": ["id", "name", "product_id", "account_id", "display_type",
                         "quantity", "price_unit", "price_subtotal"]}
        )

        for line in lines:
            # Skip non-product lines (tax lines, totals, sections, notes)
            if line.get("display_type") not in ("product", False):
                bill_summary["lines_skipped"] += 1
                continue

            # Skip lines that have display_type = False and look like debit/credit entries
            if line.get("display_type") is False:
                bill_summary["lines_skipped"] += 1
                continue

            line_name = line.get("name", "") or ""
            current_account = line.get("account_id", [None, ""])[1] if line.get("account_id") else ""
            current_account_id = line.get("account_id", [None])[0] if line.get("account_id") else None

            # Check if already categorized (not CMV)
            if current_account and DEFAULT_CMV_CODE not in current_account:
                bill_summary["lines_already_set"] += 1
                bill_summary["line_details"].append({
                    "line_id": line["id"],
                    "name": line_name,
                    "status": "ALREADY_SET",
                    "current_account": current_account,
                    "new_account": None,
                    "keyword": None,
                })
                continue

            # Classify
            result = self.engine.classify(line_name, partner_name)

            if result:
                detail = {
                    "line_id": line["id"],
                    "name": line_name,
                    "status": "CLASSIFIED",
                    "current_account": current_account,
                    "new_account": f"{result['account_code']} {result['account_name']}",
                    "new_account_id": result["account_id"],
                    "keyword": result["matched_keyword"],
                    "match_source": result["match_source"],
                }

                # Apply update if not dry-run
                if not self.dry_run:
                    try:
                        self.odoo.execute(
                            "account.move.line", "write",
                            [[line["id"]], {"account_id": result["account_id"]}]
                        )
                        detail["status"] = "UPDATED"
                    except Exception as e:
                        detail["status"] = f"ERROR: {e}"

                bill_summary["lines_classified"] += 1
                bill_summary["line_details"].append(detail)
            else:
                bill_summary["lines_no_match"] += 1
                bill_summary["line_details"].append({
                    "line_id": line["id"],
                    "name": line_name,
                    "status": "NO_MATCH",
                    "current_account": current_account,
                    "new_account": None,
                    "keyword": None,
                })

        return bill_summary

    def process_all(self, limit: int = None, bill_id: int = None) -> list:
        """Process all matching bills."""
        bills = self.fetch_draft_bills(limit=limit, bill_id=bill_id)
        print(f"\n📋 Found {len(bills)} draft vendor bill(s) to process\n")

        for i, bill in enumerate(bills, 1):
            partner = bill["partner_id"][1] if bill["partner_id"] else "?"
            print(f"  [{i}/{len(bills)}] Bill #{bill['id']} - {partner} (₡{bill['amount_total']:,.2f})")
            summary = self.process_bill(bill)
            self.results.append(summary)

            # Print inline summary
            c = summary["lines_classified"]
            n = summary["lines_no_match"]
            a = summary["lines_already_set"]
            s = summary["lines_skipped"]
            print(f"           ✅ {c} classified | ⚠️ {n} no match | 🔵 {a} already set | ⏭️ {s} skipped")

        return self.results


# ── Reporting ──────────────────────────────────────────────────────────
def print_report(results: list, dry_run: bool):
    """Print summary report to console."""
    mode = "🔍 DRY-RUN" if dry_run else "🚀 LIVE"
    total_classified = sum(r["lines_classified"] for r in results)
    total_no_match = sum(r["lines_no_match"] for r in results)
    total_already = sum(r["lines_already_set"] for r in results)
    total_bills = len(results)

    print(f"\n{'='*60}")
    print(f"  {mode} REPORT")
    print(f"{'='*60}")
    print(f"  Bills processed:        {total_bills}")
    print(f"  Lines classified:       {total_classified}")
    print(f"  Lines already set:      {total_already}")
    print(f"  Lines WITHOUT match:    {total_no_match}")
    print(f"{'='*60}")

    # Show unmatched lines
    if total_no_match > 0:
        print(f"\n⚠️  LINES WITHOUT MATCH (require manual review):")
        print(f"{'─'*60}")
        for r in results:
            for detail in r["line_details"]:
                if detail["status"] == "NO_MATCH":
                    print(f"  Bill #{r['bill_id']} ({r['partner']})")
                    print(f"    Line {detail['line_id']}: {detail['name']}")
                    print()


def save_csv_report(results: list, output_path: Path):
    """Save detailed report as CSV."""
    rows = []
    for r in results:
        for detail in r["line_details"]:
            rows.append({
                "bill_id": r["bill_id"],
                "partner": r["partner"],
                "bill_total": r["total"],
                "line_id": detail["line_id"],
                "line_name": detail["name"],
                "status": detail["status"],
                "current_account": detail.get("current_account", ""),
                "new_account": detail.get("new_account", ""),
                "matched_keyword": detail.get("keyword", ""),
                "match_source": detail.get("match_source", ""),
            })

    if not rows:
        print("  (No data to write to CSV)")
        return

    with open(output_path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)

    print(f"\n📄 CSV report saved: {output_path}")


# ── Main ───────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(
        description="Odoo Invoice Auto-Categorization Bot",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python odoo_autocategorize.py --env staging --dry-run --limit 5
  python odoo_autocategorize.py --env staging --bill-id 132627
  python odoo_autocategorize.py --env staging --limit 20
  python odoo_autocategorize.py --env production --dry-run
        """
    )
    parser.add_argument("--env", required=True, choices=["staging", "production"],
                        help="Environment to connect to")
    parser.add_argument("--dry-run", action="store_true", default=False,
                        help="Preview changes without writing to Odoo")
    parser.add_argument("--bill-id", type=int, default=None,
                        help="Process a specific bill by ID")
    parser.add_argument("--limit", type=int, default=None,
                        help="Maximum number of bills to process")
    parser.add_argument("--config", type=str, default=str(CONFIG_FILE),
                        help="Path to config JSON file")
    parser.add_argument("--no-csv", action="store_true", default=False,
                        help="Skip CSV report generation")

    args = parser.parse_args()

    # Load config
    config_path = Path(args.config)
    if not config_path.exists():
        print(f"❌ Config file not found: {config_path}")
        sys.exit(1)

    with open(config_path, "r", encoding="utf-8") as f:
        config = json.load(f)

    # Get environment settings
    env_config = config["environments"].get(args.env)
    if not env_config:
        print(f"❌ Environment '{args.env}' not found in config")
        sys.exit(1)

    if env_config.get("db") == "PENDING_DISCOVERY":
        print(f"❌ Production database name not configured yet. Please update odoo_config.json")
        sys.exit(1)

    # Banner
    mode_str = "🔍 DRY-RUN (no changes will be made)" if args.dry_run else "🚀 LIVE MODE (will update Odoo!)"
    print(f"\n{'='*60}")
    print(f"  ODOO INVOICE AUTO-CATEGORIZATION BOT")
    print(f"  Environment: {args.env.upper()}")
    print(f"  Mode: {mode_str}")
    if args.bill_id:
        print(f"  Target: Bill #{args.bill_id}")
    elif args.limit:
        print(f"  Limit: {args.limit} bills")
    else:
        print(f"  Target: ALL draft vendor bills")
    print(f"{'='*60}")

    # Safety check for live mode without --bill-id
    if not args.dry_run and not args.bill_id and args.env == "production":
        confirm = input("\n⚠️  Running LIVE on PRODUCTION for ALL bills. Type 'YES' to confirm: ")
        if confirm != "YES":
            print("Aborted.")
            sys.exit(0)

    # Connect
    odoo = OdooConnection(
        url=env_config["url"],
        db=env_config["db"],
        username=env_config["username"],
        password=env_config["password"],
    )
    if not odoo.connect():
        sys.exit(1)

    # Initialize engine
    engine = ClassificationEngine(config)
    print(f"📚 Loaded {len(engine._indexed_rules)} classification rules")

    # Process
    processor = BillProcessor(odoo, engine, dry_run=args.dry_run)
    results = processor.process_all(limit=args.limit, bill_id=args.bill_id)

    # Report
    print_report(results, args.dry_run)

    if not args.no_csv and results:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        csv_path = SCRIPT_DIR / f"odoo_report_{args.env}_{timestamp}.csv"
        save_csv_report(results, csv_path)

    # Advice
    if args.dry_run:
        print(f"\n💡 To apply changes, run again without --dry-run")


if __name__ == "__main__":
    main()
