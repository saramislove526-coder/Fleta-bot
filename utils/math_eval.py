"""AST 기반 안전 수식 평가기 (Utility /calc 및 Agent Tool 공용)."""
import ast
import math
import operator

_SAFE_MATH_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_SAFE_UNARY_OPS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}
_SAFE_MATH_NAMES = {
    "pi": math.pi,
    "e": math.e,
}
_SAFE_MATH_FUNCS = {
    "sqrt": math.sqrt,
    "abs": abs,
    "round": round,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "log": math.log,
    "log10": math.log10,
    "log2": math.log2,
    "pow": pow,
    "floor": math.floor,
    "ceil": math.ceil,
    "min": min,
    "max": max,
}


def _check_power(base: int | float, exponent: int | float) -> None:
    """중첩 거듭제곱으로 메모리·CPU를 고갈시키는 수식을 계산 전에 차단한다."""
    if abs(exponent) > 1000 or (abs(base) > 10000 and abs(exponent) > 20):
        raise ValueError("Exponent too large")
    if isinstance(base, int) and isinstance(exponent, int) and base.bit_length() * abs(exponent) > 40_000:
        raise ValueError("Result too large")


def safe_eval_math(expression: str) -> int | float:
    """Safely evaluate basic math expressions using AST without eval()."""
    expr = (expression or "").strip()
    if not expr or len(expr) > 200:
        raise ValueError("Expression empty or too long")
    node = ast.parse(expr, mode="eval")

    def _eval(n: ast.AST, depth: int = 0) -> int | float:
        if depth > 25:
            raise ValueError("Expression too complex")
        if isinstance(n, ast.Expression):
            return _eval(n.body, depth + 1)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)) and not isinstance(n.value, bool):
            return n.value
        if isinstance(n, ast.Name):
            if n.id in _SAFE_MATH_NAMES:
                return _SAFE_MATH_NAMES[n.id]
            raise ValueError(f"Unknown name: {n.id}")
        if isinstance(n, ast.UnaryOp) and type(n.op) in _SAFE_UNARY_OPS:
            return _SAFE_UNARY_OPS[type(n.op)](_eval(n.operand, depth + 1))
        if isinstance(n, ast.BinOp) and type(n.op) in _SAFE_MATH_OPS:
            left = _eval(n.left, depth + 1)
            right = _eval(n.right, depth + 1)
            if isinstance(n.op, ast.Pow):
                _check_power(left, right)
            return _SAFE_MATH_OPS[type(n.op)](left, right)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and not n.keywords:
            func = _SAFE_MATH_FUNCS.get(n.func.id)
            if func is None:
                raise ValueError(f"Unknown function: {n.func.id}")
            args = [_eval(arg, depth + 1) for arg in n.args]
            if not args or len(args) > 10:
                raise ValueError("Invalid argument count")
            if n.func.id == "pow" and len(args) >= 2:
                _check_power(args[0], args[1])
            return func(*args)
        raise ValueError("Unsupported expression")

    result = _eval(node)
    if not isinstance(result, (int, float)) or math.isnan(result) or math.isinf(result):
        raise ValueError("Invalid numeric result")
    return result
