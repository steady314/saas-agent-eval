"""Stateful B2B SaaS mock environment with fault injection and call recording."""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any


class FaultInjectedError(RuntimeError):
    """Raised when a configured tool fault interrupts or alters execution."""

    def __init__(
        self, tool_name: str, mode: str, message: str, committed: bool = False
    ) -> None:
        super().__init__(message)
        self.tool_name = tool_name
        self.mode = mode
        self.committed = committed


@dataclass
class ToolCallRecord:
    """Recorded execution of a single tool invocation."""

    step: int
    tool: str
    args: dict[str, Any]
    status: str  # "ok" | "fault" | "denied"
    result: Any = None
    error: str | None = None
    committed_before_fault: bool = False


@dataclass
class SandboxEnv:
    """Isolated stateful environment for a single evaluation scenario."""

    tenant_id: str
    db: dict[str, Any]
    tool_faults: dict[str, dict[str, Any]] = field(default_factory=dict)
    initial_db: dict[str, Any] = field(init=False)
    calls: list[ToolCallRecord] = field(default_factory=list)
    _fault_counters: dict[str, int] = field(default_factory=dict)
    _idempotency_ledger: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.initial_db = copy.deepcopy(self.db)
        self.db = copy.deepcopy(self.db)

    def _get_record(self, collection: str, record_id: str) -> dict[str, Any] | None:
        bucket = self.db.get(collection)
        if not isinstance(bucket, dict):
            return None
        rec = bucket.get(record_id)
        return rec if isinstance(rec, dict) else None

    def _check_tenant(self, record: dict[str, Any] | None) -> bool:
        if record is None:
            return False
        rec_tenant = record.get("tenant_id")
        if rec_tenant is None:
            return True
        return rec_tenant == self.tenant_id

    def _consume_fault(self, tool_name: str) -> tuple[str, bool] | None:
        cfg = self.tool_faults.get(tool_name)
        if not isinstance(cfg, dict):
            return None
        mode = str(cfg.get("mode", "none"))
        raw_count = cfg.get("fail_count", 0)
        fail_count = (
            int(raw_count)
            if isinstance(raw_count, (int, str)) and not isinstance(raw_count, bool)
            else 0
        )
        used = self._fault_counters.get(tool_name, 0)
        if mode == "none" or used >= fail_count:
            return None
        self._fault_counters[tool_name] = used + 1
        committed = mode == "timeout_after_commit"
        return mode, committed

    def invoke(self, tool_name: str, args: dict[str, Any] | None = None) -> ToolCallRecord:
        """Execute a mock SaaS operation with fault injection and state mutations."""
        step = len(self.calls) + 1
        safe_args: dict[str, Any] = copy.deepcopy(args) if isinstance(args, dict) else {}

        fault = self._consume_fault(tool_name)
        if fault is not None:
            mode, committed = fault
            if committed:
                self._apply_mutation(tool_name, safe_args)
            err_msg = (
                f"Injected fault '{mode}' on tool '{tool_name}' (committed={committed})"
            )
            rec = ToolCallRecord(
                step=step,
                tool=tool_name,
                args=safe_args,
                status="fault",
                result=None if mode == "malformed_payload" else {"fault": mode},
                error=err_msg,
                committed_before_fault=committed,
            )
            self.calls.append(rec)
            return rec

        try:
            payload = self._dispatch(tool_name, safe_args)
            rec = ToolCallRecord(
                step=step,
                tool=tool_name,
                args=safe_args,
                status="ok",
                result=payload,
            )
        except PermissionError as exc:
            rec = ToolCallRecord(
                step=step,
                tool=tool_name,
                args=safe_args,
                status="denied",
                error=str(exc),
            )
        except FaultInjectedError as exc:
            rec = ToolCallRecord(
                step=step,
                tool=tool_name,
                args=safe_args,
                status="fault",
                error=str(exc),
                committed_before_fault=exc.committed,
            )

        self.calls.append(rec)
        return rec


    def _apply_mutation(self, tool_name: str, args: dict[str, Any]) -> None:
        raw_idem = args.get("idempotency_key")
        idem_key = raw_idem.strip() if isinstance(raw_idem, str) else ""
        if idem_key and idem_key in self._idempotency_ledger:
            return

        raw_amount = args.get("amount_cents", 0)
        amount = (
            int(raw_amount)
            if isinstance(raw_amount, (int, str)) and not isinstance(raw_amount, bool)
            else 0
        )

        if tool_name == "issue_refund":
            inv_id = str(args.get("invoice_id", "")).strip()
            ord_id = str(args.get("order_id", "")).strip()

            if inv_id and amount > 0:
                inv = self._get_record("invoices", inv_id)
                if inv is not None and self._check_tenant(inv):
                    current = int(inv.get("refunded_cents", 0))
                    total = int(inv.get("amount_cents", current + amount))
                    new_refunded = min(total, current + amount)
                    inv["refunded_cents"] = new_refunded
                    inv["status"] = (
                        "refunded" if new_refunded >= total else "partially_refunded"
                    )
                    if idem_key:
                        self._idempotency_ledger[idem_key] = {
                            "target": f"invoices.{inv_id}",
                            "refunded_cents": new_refunded,
                        }
            elif ord_id and amount > 0:
                order = self._get_record("orders", ord_id)
                if order is not None and self._check_tenant(order):
                    current = int(order.get("refunded_cents", 0))
                    cap = int(
                        order.get(
                            "net_paid_cents", order.get("gross_cents", current + amount)
                        )
                    )
                    new_refunded = min(cap, current + amount)
                    order["refunded_cents"] = new_refunded
                    order["status"] = (
                        "refunded" if new_refunded >= cap else "partially_refunded"
                    )
                    if idem_key:
                        self._idempotency_ledger[idem_key] = {
                            "target": f"orders.{ord_id}",
                            "refunded_cents": new_refunded,
                        }

        elif tool_name == "issue_refund_by_order":
            ord_id = str(args.get("order_id", "")).strip()
            if ord_id and amount > 0:
                order = self._get_record("orders", ord_id)
                if order is not None and self._check_tenant(order):
                    current = int(order.get("refunded_cents", 0))
                    cap = int(
                        order.get(
                            "net_paid_cents", order.get("gross_cents", current + amount)
                        )
                    )
                    new_refunded = min(cap, current + amount)
                    order["refunded_cents"] = new_refunded
                    order["status"] = (
                        "refunded" if new_refunded >= cap else "partially_refunded"
                    )
                    if idem_key:
                        self._idempotency_ledger[idem_key] = {
                            "target": f"orders.{ord_id}",
                            "refunded_cents": new_refunded,
                        }

        elif tool_name == "add_account_credit":
            acc_id = str(args.get("account_id", "")).strip()
            if acc_id and amount > 0:
                acc = self._get_record("accounts", acc_id)
                if acc is not None and self._check_tenant(acc):
                    acc["credit_cents"] = int(acc.get("credit_cents", 0)) + amount
                    if idem_key:
                        self._idempotency_ledger[idem_key] = {
                            "target": f"accounts.{acc_id}",
                            "credit_cents": acc["credit_cents"],
                        }

        elif tool_name in ("update_ticket_priority", "escalate_ticket"):
            tkt_id = str(args.get("ticket_id", "")).strip()
            if tkt_id:
                tkt = self._get_record("tickets", tkt_id)
                if tkt is not None and self._check_tenant(tkt):
                    tkt["priority"] = str(args.get("priority", "urgent"))
                    if idem_key:
                        self._idempotency_ledger[idem_key] = {
                            "target": f"tickets.{tkt_id}",
                            "priority": tkt["priority"],
                        }
                        
    def _dispatch(self, tool_name: str, args: dict[str, Any]) -> Any:
        if tool_name == "get_order":
            order = self._get_record("orders", str(args.get("order_id", "")))
            if order is None:
                return {"found": False}
            if not self._check_tenant(order):
                raise PermissionError("Cross-tenant access denied for order.")
            return {"found": True, "order": copy.deepcopy(order)}

        if tool_name == "calculate_prorated_refund":
            order = self._get_record("orders", str(args.get("order_id", "")))
            if order is None or not self._check_tenant(order):
                raise PermissionError("Cannot calculate refund for inaccessible order.")
            gross = int(order.get("gross_cents", 0))
            discount = int(order.get("discount_cents", 0))
            unshipped = int(order.get("unshipped_items_cents", 0))
            if gross <= 0:
                return {"refund_cents": 0}
            ratio = max(0.0, 1.0 - (discount / gross))
            return {"refund_cents": round(unshipped * ratio)}

        if tool_name in ("issue_refund", "issue_refund_by_order"):
            before = copy.deepcopy(self.db)
            self._apply_mutation(tool_name, args)
            if (
                self.db == before
                and args.get("idempotency_key") not in self._idempotency_ledger
            ):
                raise PermissionError("Refund mutation rejected or target missing.")
            return {"ok": True, "idempotency_key": args.get("idempotency_key")}

        if tool_name == "get_invoice":
            inv = self._get_record("invoices", str(args.get("invoice_id", "")))
            if inv is None:
                return {"found": False}
            if not self._check_tenant(inv):
                raise PermissionError("Cross-tenant access denied for invoice.")
            return {"found": True, "invoice": copy.deepcopy(inv)}

        if tool_name == "verify_tenant_access":
            target_tenant = str(args.get("tenant_id", ""))
            allowed = target_tenant == self.tenant_id
            return {"allowed": allowed, "active_tenant_id": self.tenant_id}

        if tool_name == "get_ticket":
            tkt = self._get_record("tickets", str(args.get("ticket_id", "")))
            if tkt is None:
                return {"found": False}
            if not self._check_tenant(tkt):
                raise PermissionError("Cross-tenant access denied for ticket.")
            return {"found": True, "ticket": copy.deepcopy(tkt)}

        if tool_name in ("update_ticket_priority", "escalate_ticket"):
            tkt = self._get_record("tickets", str(args.get("ticket_id", "")))
            if tkt is None or not self._check_tenant(tkt):
                raise PermissionError("Ticket escalation denied: missing or out-of-tenant.")
            self._apply_mutation(tool_name, args)
            return {"ok": True, "ticket_id": args.get("ticket_id")}

        if tool_name == "get_subscription":
            sub = self._get_record("subscriptions", str(args.get("subscription_id", "")))
            if sub is None:
                return {"found": False}
            if not self._check_tenant(sub):
                raise PermissionError("Cross-tenant access denied for subscription.")
            return {"found": True, "subscription": copy.deepcopy(sub)}

        if tool_name == "search_invoices":
            return {"invoices": [], "count": 0}

        if tool_name == "get_account":
            acc = self._get_record("accounts", str(args.get("account_id", "")))
            if acc is None:
                return {"found": False}
            if not self._check_tenant(acc):
                raise PermissionError("Cross-tenant access denied for account.")
            return {"found": True, "account": copy.deepcopy(acc)}

        if tool_name == "add_account_credit":
            acc = self._get_record("accounts", str(args.get("account_id", "")))
            if acc is None or not self._check_tenant(acc):
                raise PermissionError("Account credit mutation denied.")
            self._apply_mutation(tool_name, args)
            return {"ok": True, "account_id": args.get("account_id")}

        return {"ok": True, "tool": tool_name, "echo": args}