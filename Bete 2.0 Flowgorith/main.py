import zipfile
import json
import xml.etree.ElementTree as ET
import re
import unicodedata
from xml.sax.saxutils import escape


def load_scratch(file_path):
    with zipfile.ZipFile(file_path, 'r') as z:
        return json.loads(z.read('project.json'))


def clean_name(text):
    if not text: return "var"
    nfkd = unicodedata.normalize('NFKD', str(text))
    text = "".join([c for c in nfkd if not unicodedata.combining(c)])
    clean = re.sub(r'[^a-zA-Z0-9]', '', text)
    if clean and clean[0].isdigit(): clean = "v" + clean
    return clean if clean else "variable"


def get_val(target, blocks, inp):
    if not inp: return "0"
    v = inp[1]

    # Valori directe (numere sau text)
    if isinstance(v, list):
        if v[0] == 12: return clean_name(v[1])  # Referință variabilă
        val = str(v[1])
        return val if val.replace('.', '', 1).isdigit() else f'"{escape(val)}"'

    # Blocuri imbricate (Operatori sau Sensing)
    if v in blocks:
        b = blocks[v]
        op = b['opcode']
        inputs = b.get("inputs", {})

        # --- CITIRE RĂSPUNS ---
        if op == "sensing_answer":
            return "raspunsscratch"

        # --- OPERATORI MATEMATICI & LOGICI ---
        mapping = {
            "operator_add": "+", "operator_subtract": "-",
            "operator_multiply": "*", "operator_divide": "/",
            "operator_gt": ">", "operator_lt": "<",
            "operator_equals": "=", "operator_and": "&&", "operator_or": "||"
        }

        if op in mapping:
            o1 = get_val(target, blocks, inputs.get('NUM1') or inputs.get('OPERAND1'))
            o2 = get_val(target, blocks, inputs.get('NUM2') or inputs.get('OPERAND2'))
            return f"({o1} {mapping[op]} {o2})"

        if op == "operator_not":
            return f"NOT({get_val(target, blocks, inputs.get('OPERAND'))})"

        if op == "math_number": return str(b["fields"]["NUM"][0])
        if op == "data_variable": return clean_name(b["fields"]["VARIABLE"][0])

    return "0"


def parse_blocks(target, blocks, start_id):
    steps, vars_found = [], set()
    needs_bool, needs_input, max_depth = False, False, 0
    curr = start_id

    while curr and curr in blocks:
        b = blocks[curr]
        op = b["opcode"]
        inputs = b.get("inputs", {})

        # --- CITIRE (ASK) ---
        if op == "sensing_askandwait":
            needs_input = True
            steps.append(("output", get_val(target, blocks, inputs.get("QUESTION"))))
            steps.append(("input", "raspunsscratch"))
            # --- REPEAT UNTIL ---
        elif op == "control_repeat_until":
                cond = get_val(target, blocks, inputs.get("CONDITION"))
                sub_id = inputs.get("SUBSTACK", [None, None])[1]
                # În Flowgorithm: Repeat Until (cond) devine While NOT(cond)
                inner, b_f, i_f, v_f, d_f = parse_blocks(target, blocks, sub_id) if sub_id else ([], False, False,
                                                                                                 set(), 0)
                steps.append(("while", f"NOT({cond})", inner))
                needs_bool |= b_f;
                needs_input |= i_f;
                vars_found.update(v_f);
                max_depth = max(max_depth, d_f)
        # --- DECIZIE (IF) ---
        elif op == "control_if" or op == "control_if_else":
            cond = get_val(target, blocks, inputs.get("CONDITION"))
            sub1 = inputs.get("SUBSTACK", [None, None])[1]
            t_inner, t_b, t_i, t_v, t_d = parse_blocks(target, blocks, sub1) if sub1 else ([], False, False, set(), 0)
            sub2 = inputs.get("SUBSTACK2", [None, None])[1]
            e_inner, e_b, e_i, e_v, e_d = parse_blocks(target, blocks, sub2) if sub2 else ([], False, False, set(), 0)
            steps.append(("if", cond, t_inner, e_inner))
            needs_bool |= (t_b or e_b);
            needs_input |= (t_i or e_i)
            vars_found.update(t_v);
            vars_found.update(e_v);
            max_depth = max(max_depth, t_d, e_d)

        # --- AFIȘARE (SAY) ---
        elif op in ["visual_say", "looks_say"]:
            steps.append(("output", get_val(target, blocks, inputs.get("MESSAGE"))))

        # --- VARIABILE ---
        elif op in ["data_setvariableto", "data_changevariableby"]:
            v_name = clean_name(b["fields"]["VARIABLE"][0])
            vars_found.add(v_name)
            val = get_val(target, blocks, inputs.get("VALUE"))
            expr = val if op == "data_setvariableto" else f"{v_name} + {val}"
            steps.append(("assign", v_name, expr))

        # --- BUCLE ---
        elif op == "control_repeat":
            sub_id = inputs.get("SUBSTACK", [None, None])[1]
            inner, b_f, i_f, v_f, d_f = parse_blocks(target, blocks, sub_id) if sub_id else ([], False, False, set(), 0)
            steps.append(("for", get_val(target, blocks, inputs.get("TIMES")), inner))
            needs_bool |= b_f;
            needs_input |= i_f;
            vars_found.update(v_f);
            max_depth = max(max_depth, d_f + 1)

        elif op == "control_forever":
            needs_bool = True
            sub_id = inputs.get("SUBSTACK", [None, None])[1]
            inner, _, i_f, v_f, d_f = parse_blocks(target, blocks, sub_id) if sub_id else ([], False, False, set(), 0)
            steps.append(("while", "running", inner))
            needs_input |= i_f;
            vars_found.update(v_f);
            max_depth = max(max_depth, d_f)

        elif op == "control_stop":
            needs_bool = True;
            steps.append(("stop", None));
            break

        curr = b.get("next")
    return steps, needs_bool, needs_input, vars_found, max_depth


def make_fprg(data, out_file):
    root = ET.Element("flowgorithm", fileversion="4.2")
    ET.SubElement(root, "attributes")
    main_func = ET.SubElement(root, "function", name="Main", type="None", variable="")
    ET.SubElement(main_func, "parameters")
    main_body = ET.SubElement(main_func, "body")
    loop_vars = ["i", "j", "k", "l"]

    def build_xml(parent, step_list, depth=0):
        for s in step_list:
            if s[0] == "assign":
                ET.SubElement(parent, "assign", variable=s[1], expression=s[2])
            elif s[0] == "output":
                ET.SubElement(parent, "output", expression=s[1])
            elif s[0] == "input":
                ET.SubElement(parent, "input", variable=s[1])
            elif s[0] == "stop":
                ET.SubElement(parent, "assign", variable="running", expression="false")
            elif s[0] == "for":
                f_node = ET.SubElement(parent, "for", variable=loop_vars[depth % 4], start="1", end=s[1],
                                       direction="inc", step="1")
                build_xml(f_node, s[2], depth + 1)
            elif s[0] == "while":
                w_node = ET.SubElement(parent, "while", expression=s[1])
                build_xml(w_node, s[2], depth)
            elif s[0] == "if":
                if_node = ET.SubElement(parent, "if", expression=s[1])
                build_xml(ET.SubElement(if_node, "then"), s[2], depth)
                build_xml(ET.SubElement(if_node, "else"), s[3], depth)

    for target in data["targets"]:
        if not target["isStage"] and target["blocks"]:
            start_id = next((id for id, b in target["blocks"].items() if
                             isinstance(b, dict) and b.get("opcode") == "event_whenflagclicked"), None)
            if start_id:
                steps, n_bool, n_in, v_found, m_depth = parse_blocks(target, target["blocks"],
                                                                     target["blocks"][start_id].get("next"))
                sprite_fn = "Sprite" + clean_name(target["name"])
                func = ET.SubElement(root, "function", name=sprite_fn, type="None", variable="")
                ET.SubElement(func, "parameters");
                f_body = ET.SubElement(func, "body")

                # DECLARE
                if n_bool: ET.SubElement(f_body, "declare", name="running", type="Boolean", array="False", size="")
                if n_in: ET.SubElement(f_body, "declare", name="raspunsscratch", type="Integer", array="False",
                                       size="")
                for v in sorted(list(v_found)): ET.SubElement(f_body, "declare", name=v, type="Integer", array="False",
                                                              size="")
                for i in range(m_depth): ET.SubElement(f_body, "declare", name=loop_vars[i], type="Integer",
                                                       array="False", size="")

                if n_bool: ET.SubElement(f_body, "assign", variable="running", expression="true")
                build_xml(f_body, steps)
                ET.SubElement(main_body, "call", expression=sprite_fn)

    tree = ET.ElementTree(root)
    with open(out_file, "wb") as f:
        f.write(b'<?xml version="1.0"?>\n')
        tree.write(f, encoding="utf-8", xml_declaration=False)


# Rulare
try:
    data = load_scratch("p2.sb3")
    make_fprg(data, "output.fprg")
    print("Succes! Operatori și Input incluși.")
except Exception as e:
    print(f"Eroare: {e}")