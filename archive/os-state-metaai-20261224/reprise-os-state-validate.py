#!/usr/bin/env python3
"""Validateur bibliothèque standard pour reprise.os_state/1.
Usage : python3 reprise-os-state-validate.py reprise-os-state.example.json reprise-os-event-mapping.json
"""
import json, sys
FORBIDDEN = {"prompt","content","message","arguments","argv","env","cwd","path","paths","name","command","stdout","stderr","secret","token","password","url","host","hostname","ip","address","pid","ppid","uid","gid","fd","query","identity","user","tty","malware_name","attr_name","attr_value","socket_path","item_path","app_path","mount_path","device"}
MASKS = {"class_mask":1023,"zones_read_mask":255,"zones_write_mask":255,"destination_classes_mask":31,"port_classes_mask":31,"tcc_service_mask":127}
def walk(x, path="$"):
    if isinstance(x, dict):
        for k,v in x.items():
            if k in FORBIDDEN:
                raise ValueError(f"champ interdit {path}.{k}")
            if k in MASKS and v is not None and not 0 <= v <= MASKS[k]:
                raise ValueError(f"masque hors bornes {path}.{k}={v}")
            walk(v, f"{path}.{k}")
    elif isinstance(x, list):
        for i,v in enumerate(x):
            walk(v, f"{path}[{i}]")
def check_os(s, where):
    if s["schema_version"] != "reprise.os_state/1":
        raise ValueError(f"{where}: version inconnue")
    if s["scope"] == "whole_system":
        raise ValueError(f"{where}: périmètre whole_system interdit en version 1")
    if s["sensor"]["network_source"] == "none":
        bad = [k for k,v in s["network"].items() if v is not None]
        if bad:
            raise ValueError(f"{where}: réseau journalisé sans source réseau: {bad}")
    if s["sensor"]["es_source"] == "none":
        for group in ["exec","files","ipc","memory","system"]:
            bad = [k for k,v in s[group].items() if v is not None]
            if bad:
                raise ValueError(f"{where}: groupe {group} journalisé sans source Endpoint Security: {bad}")
    if s["sensor"]["resource_source"] == "none":
        bad = [k for k,v in s["resources"].items() if v is not None]
        if bad:
            raise ValueError(f"{where}: ressources journalisées sans source: {bad}")
def main():
    ex_path = sys.argv[1] if len(sys.argv)>1 else "reprise-os-state.example.json"
    map_path = sys.argv[2] if len(sys.argv)>2 else "reprise-os-event-mapping.json"
    ex = json.load(open(ex_path))
    walk(ex)
    check_os(ex["decision_os_state"], "decision_os_state")
    check_os(ex["completion_os_state"], "completion_os_state")
    probs = ex["os_prediction"]["event_probs"]
    out = ex["os_outcome"]
    if set(probs) != set(out):
        raise ValueError("prédiction et issue système: clés différentes")
    brier = sum((p-(1 if out[k] else 0))**2 for k,p in probs.items())/len(probs)
    if abs(brier-ex["os_scoring"]["brier_mean"]) > 0.002:
        raise ValueError(f"brier système recalculé {brier:.4f}, journalisé {ex['os_scoring']['brier_mean']}")
    reg = json.load(open(map_path))
    seen = set()
    for ev in reg["events"]:
        if ev["es_event"] in seen:
            raise ValueError(f"événement en double dans le registre: {ev['es_event']}")
        seen.add(ev["es_event"])
        if ev["disposition"] == "subscribe" and ev["journal_class"] == "none":
            raise ValueError(f"{ev['es_event']}: souscrit sans classe journalisable")
        if ev["disposition"] != "subscribe" and ev["extract"] not in ("none","count_only"):
            raise ValueError(f"{ev['es_event']}: extraction interdite hors souscription")
        for field in ev["extract"].replace(" ","").split(","):
            if field in FORBIDDEN:
                raise ValueError(f"{ev['es_event']}: extraction de champ interdit {field}")
    sub = sum(1 for ev in reg["events"] if ev["disposition"]=="subscribe")
    print(f"OK: 2 états système, aucun champ de contenu, brier cohérent, registre {len(seen)} événements dont {sub} souscrits")
if __name__ == "__main__":
    main()
