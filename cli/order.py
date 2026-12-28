import argparse
import json

from cli import call_bridge_api, get_cli_env
from cli.core import die
from cli.env_files import load_env_of_stack


def run(args: argparse.Namespace) -> None:
    cli_env = get_cli_env()
    load_env_of_stack(cli_env)

    qty: int = args.quantity
    symbol: str = args.symbol
    order_type: str = args.order_type.upper()
    limit_price: float | None = args.limit_price
    currency: str = args.currency or "USD"
    exchange: str = args.exchange or "SMART"
    tif: str = args.tif.upper()
    outside_rth: bool = args.outside_rth

    if order_type == "LMT" and limit_price is None:
        die("lmtPrice required for LMT orders")

    action = "SELL" if qty < 0 else "BUY"
    abs_qty = abs(qty)

    # Build payload using the same structure as PlaceOrderRequest
    contract = {
        "symbol": symbol,
        "secType": "STK",
        "exchange": exchange,
        "currency": currency,
    }

    order: dict[str, str | int | float | bool] = {
        "action": action,
        "totalQuantity": abs_qty,
        "orderType": order_type,
        "tif": tif,
        "outsideRth": outside_rth,
    }

    if order_type == "LMT" and limit_price is not None:
        order["lmtPrice"] = limit_price

    payload = {"contract": contract, "order": order}

    price_str = f" @ ${limit_price}" if limit_price is not None else ""
    flags = []
    if tif != "DAY":
        flags.append(tif)
    if outside_rth:
        flags.append("outsideRth")
    flags_str = f" [{', '.join(flags)}]" if flags else ""

    print(f"Placing order: {action} {abs_qty} {symbol} {order_type}"
          f"{price_str} ({currency}/{exchange}){flags_str}")

    data = call_bridge_api("/ibkr/order", cli_env=cli_env, data=payload)
    print(json.dumps(data, indent=4))
