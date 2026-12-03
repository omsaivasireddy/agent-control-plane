"""Model pricing.

Prices are USD per million tokens. Because one token at $X per million costs exactly X
micro-USD, ``cost_micros = input_tokens * input_price + output_tokens * output_price``.
A model with no configured price yields ``None`` rather than a made-up zero.
"""

from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ModelPrice:
    input: float
    output: float


class PriceTable:
    def __init__(self, prices: Mapping[str, Mapping[str, float]] | None = None) -> None:
        parsed: dict[str, ModelPrice] = {}
        for model, price in (prices or {}).items():
            try:
                input_price = float(price["input"])
                output_price = float(price["output"])
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError(
                    f"price for {model!r} needs numeric 'input' and 'output'"
                ) from exc
            if input_price < 0 or output_price < 0:
                raise ValueError(f"price for {model!r} cannot be negative")
            parsed[model] = ModelPrice(input=input_price, output=output_price)
        self._prices = parsed

    def cost_micros(
        self, model: str, input_tokens: int, output_tokens: int
    ) -> int | None:
        price = self._prices.get(model)
        if price is None:
            return None
        return round(input_tokens * price.input + output_tokens * price.output)
