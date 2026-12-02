```python
def evaluate(src: str):
    if not isinstance(src, str):
        return "SYNTAX"

    limit = 10**18
    n = len(src)
    tokens = []
    i = 0

    while i < n:
        ch = src[i]
        if ch == " " or ch == "\t" or ch == "\n":
            i += 1
        elif "0" <= ch <= "9":
            j = i + 1
            while j < n and "0" <= src[j] <= "9":
                j += 1
            length = j - i
            if length >= 2 and ch == "0":
                return "SYNTAX"
            val = None if length > 19 else int(src[i:j])
            tokens.append(("NUM", val))
            i = j
        elif "a" <= ch <= "z" or ch == "_":
            j = i + 1
            while j < n:
                c = src[j]
                if ("a" <= c <= "z") or ("0" <= c <= "9") or c == "_":
                    j += 1
                else:
                    break
            tokens.append(("NAME", src[i:j]))
            i = j
        elif ch in "+-*/%^()=;":
            tokens.append((ch, None))
            i += 1
        else:
            return "SYNTAX"

    ntok = len(tokens)
    if ntok == 0:
        return "SYNTAX"

    bin_info = {
        "+": (1, True),
        "-": (1, True),
        "*": (2, True),
        "/": (2, True),
        "%": (2, True),
        "^": (4, False),
    }

    stmts = []
    pos = 0

    while pos < ntok:
        target = None
        if tokens[pos][0] == "NAME" and pos + 1 < ntok and tokens[pos + 1][0] == "=":
            target = tokens[pos][1]
            pos += 2

        rpn = []
        op_stack = []
        expect_operand = True

        while pos < ntok:
            kind, val = tokens[pos]
            if expect_operand:
                if kind == "NUM":
                    rpn.append(("NUM", val))
                    expect_operand = False
                    pos += 1
                elif kind == "NAME":
                    rpn.append(("LOAD", val))
                    expect_operand = False
                    pos += 1
                elif kind == "+":
                    op_stack.append(("U+", 3, False))
                    pos += 1
                elif kind == "-":
                    op_stack.append(("U-", 3, False))
                    pos += 1
                elif kind == "(":
                    op_stack.append(("(", 0, False))
                    pos += 1
                else:
                    return "SYNTAX"
            else:
                if kind in bin_info:
                    prec, left_assoc = bin_info[kind]
                    while op_stack:
                        top_op, top_prec, _ = op_stack[-1]
                        if top_op == "(":
                            break
                        if top_prec > prec or (top_prec == prec and left_assoc):
                            op_stack.pop()
                            rpn.append((top_op, None))
                        else:
                            break
                    op_stack.append((kind, prec, left_assoc))
                    expect_operand = True
                    pos += 1
                elif kind == ")":
                    while op_stack and op_stack[-1][0] != "(":
                        rpn.append((op_stack.pop()[0], None))
                    if not op_stack:
                        return "SYNTAX"
                    op_stack.pop()
                    pos += 1
                elif kind == ";":
                    break
                else:
                    return "SYNTAX"

        if expect_operand:
            return "SYNTAX"

        while op_stack:
            top_op, _, _ = op_stack.pop()
            if top_op == "(":
                return "SYNTAX"
            rpn.append((top_op, None))

        stmts.append((target, rpn))

        if pos < ntok:
            pos += 1
            if pos == ntok:
                break

    env = {}
    last_val = 0

    for target, rpn in stmts:
        stack = []
        for op, arg in rpn:
            if op == "NUM":
                if arg is None or arg > limit:
                    return "OVERFLOW"
                stack.append(arg)
            elif op == "LOAD":
                if arg not in env:
                    return "UNDEFINED"
                stack.append(env[arg])
            elif op == "U+":
                pass
            elif op == "U-":
                v = -stack[-1]
                if v > limit or v < -limit:
                    return "OVERFLOW"
                stack[-1] = v
            else:
                b = stack.pop()
                a = stack.pop()
                if op == "+":
                    res = a + b
                elif op == "-":
                    res = a - b
                elif op == "*":
                    res = a * b
                elif op == "/":
                    if b == 0:
                        return "DIV_ZERO"
                    res = abs(a) // abs(b)
                    if (a < 0) ^ (b < 0):
                        res = -res
                elif op == "%":
                    if b == 0:
                        return "DIV_ZERO"
                    q = abs(a) // abs(b)
                    if (a < 0) ^ (b < 0):
                        q = -q
                    res = a - b * q
                else:
                    if b < 0:
                        return "NEG_EXP"
                    if b == 0 or a == 1:
                        res = 1
                    elif a == 0:
                        res = 0
                    elif a == -1:
                        res = -1 if (b & 1) else 1
                    elif b >= 60:
                        return "OVERFLOW"
                    else:
                        res = a**b
                if res > limit or res < -limit:
                    return "OVERFLOW"
                stack.append(res)

        last_val = stack[0]
        if target is not None:
            env[target] = last_val

    return last_val
```
