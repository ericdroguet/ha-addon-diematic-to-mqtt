"""French, read-only HTML view of the heating-journal projection."""
from datetime import datetime, timezone
from html import escape
from math import isfinite
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:
    PARIS = ZoneInfo("Europe/Paris")
except ZoneInfoNotFoundError:
    PARIS = None


ACTIONS = {
    "observe": "Observation", "hold": "Maintien de la consigne",
    "veto": "Décision bloquée", "propose": "Modification proposée",
    "apply": "Commande émise", "applied": "Commande appliquée", "confirmed": "Commande confirmée",
    "restore": "Restitution engagée", "restored": "Restitution confirmée",
    "manual": "Intervention manuelle", "unknown": "Décision inconnue",
}
REFERENCE_WAIT = "attente_reference_confort_eau_et_cycles"
REASONS = {
    "pause_avant_nouvel_essai": "La régulation laisse le chauffage se stabiliser avant un nouvel essai.",
    "incident_danfoss_en_cours": "Une commande Danfoss reste à vérifier.",
    "historique_danfoss_non_probant": "L’historique ne permet pas de confirmer l’origine de la consigne.",
    "independance_essai_local_non_confirmee": "Le pilote ne peut pas encore isoler la correction de l’incident Danfoss.",
    "consigne_initiale_retablie_en_mode_manuel": "La consigne initiale est rétablie en mode manuel.",
    "confirmation_tendance_c": "La régulation vérifie si la tendance se maintient.",
    "defaut_wilo_signale": "Le circulateur Wilo signale un défaut.",
    "couverture_des_pieces_incomplete": "Les mesures ou les programmes restent à vérifier.",
    "palier_refuse_dans_un_contexte_comparable": "Ce palier a déjà eu un effet défavorable dans des conditions comparables.",
    "limite_basse_du_circuit": "Le circuit a atteint sa consigne minimale.",
    "comparaison_energetique_en_attente_ou_defavorable": "Le bilan du palier précédent ne justifie pas une nouvelle baisse.",
    "demande_c_stable": "La demande de chauffage ne justifie pas de changer le circuit C.",
    "surchauffe_piece": "La température d’une pièce est déjà trop élevée.",
    "reserve_eau_insuffisante": "La réserve de température d’eau est insuffisante.",
    "limite_chaudiere_atteinte": "La chaudière a atteint sa limite.",
    "compteur_wilo_non_actualise": "Le compteur Wilo n’a pas transmis de nouvelle mesure.",
    "suivi_essai_absent": "Les mesures de suivi de l’essai manquent.",
    "couverture_des_pieces_modifiee": "Les pièces mesurées ont changé pendant l’essai.",
    "depart_c_ne_suit_pas_sa_consigne": "La température de départ d’eau s’écarte de sa cible.",
    "confort_stable_a_la_cible": "Les températures sont stables et les cibles sont atteintes.",
    "source_ambiante_indisponible": "La température ambiante n’est pas disponible.",
    "correction_locale_proposee": "Une correction de la consigne Danfoss est envisagée.",
    "intention_commande": "Une modification de la consigne Danfoss a été préparée.",
    "intention_retour": "Le retour à la consigne précédente a été préparé.",
    "consigne_nouveau_creneau_confirmee": "La consigne prévue pour le nouveau créneau est confirmée.",
    "consigne_initiale_deja_retablie": "La consigne initiale est déjà rétablie.",
    "quarantaine_danfoss": "La commande de cette pièce est suspendue après un incident Danfoss.",
    "commande_confirmee_dans_ha": "Home Assistant confirme la nouvelle consigne Danfoss.",
    "retour_confirme_dans_ha": "Home Assistant confirme le retour à la consigne précédente.",
    "correction_locale_en_cours": "La correction temporaire de la consigne Danfoss est en cours.",
    "palier_circuit_en_cours": "Le palier du circuit C est en cours.",
    "palier_circuit_conserve": "Le palier du circuit C est conservé.",
    "confirmation_commande_attendue": "La nouvelle consigne reste à confirmer.",
    "confirmation_retour_attendue": "Le retour à la consigne précédente reste à confirmer.",
    "commande_circuit_non_confirmee_modbus": "La relecture Modbus ne confirme pas la consigne du circuit.",
    "effet_danfoss_observe_apres_restitution": "La pièce a été mesurée après le retour à la consigne précédente.",
    "amelioration_observee": "Amélioration observée",
    "effet_non_mesurable": "Non mesurable",
    "defavorable": "Défavorable",
    "indetermine": "Indéterminé",
    "marge_preservee": "Marge de confort préservée",
    "pilotage_maison_desactive": "Le pilotage de la maison est désactivé.",
    "circuit_adaptatif_desactive": "La régulation automatique du circuit C est désactivée.",
    "marge_apres_essai_non_concluant": "Gain non établi. Avant une autre baisse, il faut 0,3 °C de marge en cuisine et au séjour.",
    "confort_fragile": "Une pièce est sous sa cible ou se refroidit. La baisse est différée.",
    "marge_pieces_de_vie_insuffisante": "La cuisine et le séjour ont trop peu de marge pour baisser le circuit.",
    "surchauffe_en_demande": "Une pièce déjà chaude demande encore du chauffage. Vérifier la répartition.",
    "marge_chaudiere_insuffisante": "La marge disponible ne permet pas une hausse du circuit.",
    "marge_confort": "La marge de confort permet un essai de baisse de 0,5 °C.",
    "deficit_collectif_confirme": "Plusieurs pièces demandent de la chaleur et restent sous leur cible.",
    REFERENCE_WAIT: "La régulation vérifie le confort, la température de l’eau et les cycles de chauffe avant de choisir un palier.",
    "confort_degrade": "Le confort s’est dégradé.",
    "nouveau_releve_icon_attendu": "Attendre un relevé Icon publié après l’interruption.",
    "variation_icon_a_confirmer": "Variation Icon inhabituelle. Attendre des relevés stables sur six minutes.",
    "deux_rapports_ambiants_attendus": "Deux relevés de température ambiante sont attendus.",
    "incident_ou_delai_entre_paliers": "Incident ou délai entre deux paliers.",
    "intention_palier_circuit": "Changement de palier envisagé sur le circuit.",
    "palier_circuit_confirme_modbus": "Palier du circuit confirmé par relecture Modbus.",
    "registre_relu_au_pont_simule": "Le pont simulé a relu son registre.",
    "repli_circuit_confirme": "La restitution du circuit est confirmée.",
    "essai_unique_bail_pont_indisponible": "Le pont ne confirme pas sa capacité de restitution autonome.",
    "essai_unique_source_ou_circuit_non_configure": "La source d’ambiance ou le circuit adaptatif reste à configurer.",
    "essai_unique_suspend_corrections_locales": "L’essai unique suspend les nouvelles corrections locales.",
    "essai_unique_deja_consomme": "L’autorisation ne permet plus de nouveau palier.",
    "essai_unique_confirmation_incertaine": "La confirmation de l’essai manque.",
    "essai_unique_echeance": "L’échéance du palier est atteinte.",
    "essai_unique_desarme": "L’essai est désarmé.",
    "essai_unique_redemarre": "Le coordinateur a redémarré.",
    "essai_unique_preuves_perdues": "Les preuves requises pour poursuivre l’essai manquent.",
    "essai_unique_restitue_par_le_pont": "Le pont a confirmé la restitution autonome.",
    "essai_unique_annule_par_arret_operateur": "L’arrêt opérateur a annulé le ticket avant l’application du palier.",
    "essai_unique_arret_operateur_demande": "Arrêt opérateur demandé. L’accord du pont reste attendu.",
    "essai_unique_arret_operateur_accepte": "Le pont a accepté l’arrêt. La restitution reste à vérifier.",
    "essai_unique_arret_operateur_confirme": "Restitution relue et attribuée pendant l’arrêt opérateur.",
    "essai_unique_arret_operateur_historique": "Le reçu conservé atteste une restitution antérieure pendant l’arrêt opérateur.",
    "essai_unique_arret_sans_restitution_attribuee": "La preuve du pont ne permet pas d’attribuer la restitution de cet essai.",
    "essai_unique_arrete_au_pont": "Le pont a confirmé la restitution après l’arrêt opérateur.",
    "essai_unique_restitution_historique_confirmee": "Le pont conserve la preuve datée d’une restitution antérieure.",
    "lecture_ha_indisponible": "La lecture des états Home Assistant est indisponible.",
}
ORIGINS = {
    "measured": "mesurée", "estimated": "estimée", "derived": "calculée", "unknown": "inconnue",
}
CONFIDENCE = {"high": "élevée", "medium": "moyenne", "low": "faible", "unknown": "inconnue"}
MISSING = "Non renseigné"
SOURCES = {
    "thermostatic_head": "Tête thermostatique", "thermostat_group": "Groupe de thermostats",
    "danfoss_icon": "Danfoss Icon", "room_probe": "Sonde d’ambiance", "diematic": "Diematic", "open_meteo": "Open-Meteo",
    "wilo": "Wilo", "fuel_counter": "Compteur de fioul", "room_schedule": "Planning de la pièce",
    "thermal_model": "Modèle thermique", "synthetic": "Source synthétique",
}
CLOCKS = {
    "last_reported": "dernier rapport", "last_updated": "dernière mise à jour",
    "acquired_at": "acquisition", "issued_at": "émission", "computed_at": "calcul",
    "retrieved_at": "récupération",
}

CSS = """
:root{color-scheme:light;--ink:#172e32;--muted:#516669;--line:#dce4e2;--paper:#f2f5f3;--accent:#056454;
--pad:clamp(.95rem,3vw,1.35rem)}
*{box-sizing:border-box}body{margin:0;color:var(--ink);background:var(--paper);overflow-wrap:anywhere;
font:1rem/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Arial,"DejaVu Sans",sans-serif;font-variant-numeric:tabular-nums}
h1,h2,h3,p,dl,dd,figure,ul{margin:0}h1,h2,h3{line-height:1.22;letter-spacing:-.02em}
h1{font-size:clamp(1rem,5vw,1.22rem)}h2{font-size:1.15rem}h3{font-size:1rem}a,summary{color:var(--accent);text-underline-offset:.2em}
summary{cursor:pointer;font-weight:600;padding:.65rem 0}
:focus-visible{outline:3px solid #c16e0f;outline-offset:2px}
.skip{position:absolute;left:1rem;top:-5rem;padding:.4rem;background:white}.skip:focus{top:.3rem}
header>div,main,footer{max-width:71rem;margin:auto;padding:0 clamp(.72rem,3.8vw,2rem)}
.top,nav,.pair,footer{display:flex;align-items:center;justify-content:space-between;gap:.45rem;flex-wrap:wrap}
.top{padding:.95rem 0 .6rem}small,.meta,.empty,dt{font-size:.84rem;color:var(--muted)}
.top .meta{margin-top:.17rem}.refresh,nav a,footer a{font-size:.91rem;font-weight:600;text-decoration:none;padding:.68rem .25rem}
.refresh{padding:.68rem .72rem;background:white;border-radius:.72rem;border:1px solid var(--line)}
nav{border-top:1px solid var(--line)}nav a:hover,footer a:hover,.refresh:hover{text-decoration:underline}
.replay{background:#ffde91;color:#4f3400;padding:.58rem;text-align:center;font-size:.92rem;font-weight:700}
main,.overview,.split,.charts,.facts,.measures{display:grid;grid-template-columns:minmax(0,1fr);gap:.9rem;align-items:start}
.card,.analysis{min-width:0;background:white;border:1px solid var(--line);border-radius:1rem;padding:var(--pad)}
.decision{background:#123d3e;color:white;border:0;padding:clamp(1.05rem,4vw,1.55rem)}
.decision .pair{color:#c4e6de;font-size:.83rem;font-weight:600}
.setting{font-size:1.32rem;color:white;letter-spacing:-.02em}
.decision h2{margin:.8rem 0 .4rem;font-size:clamp(1.38rem,4vw,1.75rem);letter-spacing:-.025em}
.decision .tag time,.decision .next time{white-space:nowrap}.decision .tag{font-weight:600;color:#93e5c7}.decision .warn{color:#ffdc91}
.decision .reason{color:#f1fcf8}.decision p+p,.transition,.result,.next{margin-top:.42rem}
.decision .result,.decision .next{color:#c4e6de;font-size:.92rem}
.decision aside{margin-top:.85rem;padding:.7rem 0 0 .75rem;border-left:3px solid #ffdc91;font-size:.9rem}
.decision details{border-top:1px solid #49706e;margin-top:.85rem;font-size:.9rem}
.decision summary{color:#cfefe5;font-size:.88rem}.decision details:not([open]) summary{margin-bottom:-.6rem}
.decision small,.decision dt{color:#b6d6d1}.decision :focus-visible{outline-color:#ffdc91}
.facts,.measures{grid-template-columns:repeat(auto-fit,minmax(min(100%,12rem),1fr));gap:.75rem}
.facts,.measures,.subhead{margin-block:.75rem}.reading small{display:block}.value{font-size:1.1rem;font-weight:700}
.room-line{display:grid;grid-template-columns:minmax(0,1fr) 4.3rem 4.25rem 3.25rem;gap:.25rem;align-items:center;text-align:right}
.room-line>*:first-child{text-align:left}.head{font-size:.8rem;color:var(--muted);padding:.9rem 0 .35rem}
.room{border-top:1px solid var(--line)}.room summary{font-size:.92rem;color:var(--ink);font-weight:500;min-height:3rem}
.room summary::-webkit-details-marker{display:none}.room summary>span:first-child{display:flex;align-items:center}
.room summary>span:first-child:before{content:"";margin-right:.45rem;width:.38rem;height:.38rem;border:solid #698783;border-width:0 .12rem .12rem 0;
transform:rotate(-45deg);flex:none}.room[open] summary>span:first-child:before{transform:rotate(45deg)}
.room .low,.room .heat{color:#964300;font-weight:700}.room-info{background:#f3f6f5;padding:.75rem;border-radius:.6rem;
font-size:.9rem;margin-bottom:.65rem}.room-info p+p{margin-top:.6rem}.room-info summary{padding-bottom:0}
.room-info small{color:#445b60}.passive{margin-top:.5rem}.timeline{list-style:none;padding:0}
.timeline li{display:grid;grid-template-columns:3.35rem minmax(0,1fr);gap:.6rem;padding:.95rem 0;border-top:1px solid var(--line);font-size:.92rem}
.timeline li.trend{display:block;border-top:0;padding:0}
#journal h2{margin-bottom:.8rem}.timeline a{display:block;font-weight:650;font-size:.86rem;text-decoration:none}
.timeline a:hover{text-decoration:underline}.timeline time span{display:block;color:var(--muted);font-size:.78rem;font-weight:450}
.timeline .reason,.timeline .result,.timeline .next{font-size:.88rem;color:var(--muted);margin-top:.23rem}
.confirm{color:var(--accent);font-weight:700}.timeline .tag{font-size:.83rem;color:var(--muted);margin-bottom:.12rem}
.timeline .transition{font-weight:650}.timeline small{font-size:.79rem}
.analysis{padding-top:0;padding-bottom:0}.analysis>summary{padding:1rem 0}.analysis[open]{padding-bottom:var(--pad)}
.charts,.extra{margin:1rem 0}.chart{padding:.75rem;border:1px solid var(--line);border-radius:.7rem;min-width:0}
.chart svg{width:100%;height:auto;display:block}.chart text{fill:var(--muted);font:11px -apple-system,Arial,"DejaVu Sans",sans-serif}
.chart .axis{stroke:var(--line)}.legend{display:flex;flex-wrap:wrap;gap:.25rem 1.1rem;padding:0;margin:.55rem 0;list-style:none;font-size:.9rem}
.legend li{margin-right:.5rem}.legend .track-0{color:var(--accent)}.legend .track-1{color:#9b4a18}.chart svg .track-1{stroke:#9b4a18}
.chart svg .line.track-1{stroke-dasharray:5 3}.line{fill:none;stroke:var(--accent);stroke-width:2}.dot{stroke:var(--accent);fill:white;stroke-width:2}
.table-wrap table,.table-wrap tbody{display:block;width:100%;font-size:.9rem}
.table-wrap thead{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
.table-wrap tr{display:grid;grid-template-columns:1fr auto;align-items:start;gap:.24rem .4rem;
border-top:1px solid var(--line);padding:.65rem 0}
.table-wrap td:first-child{grid-column:1/-1;font-size:.81rem;color:var(--muted)}
.table-wrap td:nth-child(3){font-weight:700}
.table-wrap td:nth-child(n+4){color:var(--muted);font-size:.82rem}
.table-wrap td:nth-child(4):before{content:"Origine "}
.table-wrap td:nth-child(5):before{content:"Confiance "}
footer{padding-top:.65rem;padding-bottom:2rem}
@media(max-width:23rem){.room-line{grid-template-columns:minmax(0,1fr) 3.65rem 3.65rem 2.85rem}.room summary{font-size:.82rem}
.refresh,nav a{font-size:.8rem}.refresh{padding:.68rem .35rem}.top .meta{font-size:.78rem}}
@media(min-width:46rem){.split,.charts{grid-template-columns:repeat(2,minmax(0,1fr))}
.room-line{grid-template-columns:minmax(0,1fr) 5rem 5rem 4rem}}
@media(min-width:57rem){main{grid-template-columns:minmax(0,1.12fr) minmax(0,1fr)}
#journal{grid-column:2}.analysis{grid-column:1/-1}nav{justify-content:flex-start;gap:0}nav a{margin-right:1.75rem}}
@media print{body{background:white}.decision,.decision *{background:white!important;color:var(--ink)!important}
nav,.skip,.refresh,footer{display:none}.card{break-inside:avoid}}
"""


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _rows(value):
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _text(value, default=MISSING):
    return escape(value.strip()) if isinstance(value, str) and value.strip() else default


def _number(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value):
        return value
    return None


def _formatted(value):
    return format(value, ".10g").replace(".", ",")


def _instant(raw):
    if not isinstance(raw, str):
        return None
    try:
        instant = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return instant.astimezone(timezone.utc) if instant.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def _time(raw):
    instant = _instant(raw)
    if instant is None:
        return "Horodatage inconnu"
    if PARIS is None:
        return f'<time datetime="{instant.isoformat()}">{instant:%d/%m/%Y %H:%M:%S} UTC</time>'
    local = instant.astimezone(PARIS)
    utc = instant.strftime("%d/%m %H:%M:%S") if local.date() != instant.date() else instant.strftime("%H:%M:%S")
    return f'<time datetime="{instant.isoformat()}">{local:%d/%m/%Y %H:%M:%S} Paris</time> <small>({utc} UTC)</small>'


def _action(obj):
    raw = obj.get("action")
    if obj.get("reason") == "quarantaine_danfoss" and raw == "veto":
        return "Retour Danfoss non confirmé"
    if _evaluating(obj):
        return "Évaluation en cours"
    if raw == "observe":
        labels = {"correction_locale_en_cours": "Correction en cours",
                  "palier_circuit_en_cours": "Palier en cours",
                  "confirmation_commande_attendue": "Confirmation attendue",
                  "confirmation_retour_attendue": "Retour à confirmer",
                  "effet_danfoss_observe_apres_restitution": "Bilan après restitution",
                  "consigne_nouveau_creneau_confirmee": "Nouveau créneau",
                  "consigne_initiale_deja_retablie": "Consigne déjà rétablie",
                  "confirmation_tendance_c": "Tendance à confirmer"}
        reason = obj.get("reason")
        if isinstance(reason, str) and reason in labels:
            return labels[reason]
    if raw == "apply" and obj.get("reason") == "confirmation_commande_attendue":
        return "Commande émise · à confirmer"
    if raw == "restore" and obj.get("reason") == "confirmation_retour_attendue":
        return "Retour envoyé · à confirmer"
    if raw == "restore" and obj.get("reason") == "intention_retour":
        return "Restitution prévue"
    return ACTIONS.get(raw, _text(raw, "Décision inconnue")) if isinstance(raw, str) else "Décision inconnue"


def _reason(raw, default=MISSING):
    if isinstance(raw, str) and raw in REASONS:
        return REASONS[raw]
    if isinstance(raw, str) and "_" in raw and raw.isascii() and raw.isidentifier():
        return _text(raw.replace("_", " ").capitalize(), default)
    return _text(raw, default)


def _confidence(raw):
    return CONFIDENCE.get(raw, "inconnue") if isinstance(raw, str) else "inconnue"


def _origin(raw):
    return ORIGINS.get(raw, "inconnue") if isinstance(raw, str) else "inconnue"


def _value(obj):
    value = _number(obj.get("value"))
    if value is None:
        return "Inconnu"
    return f'{_formatted(value)} {_text(obj.get("unit"), "")}'.rstrip()


def _reading(title, raw):
    obj = _mapping(raw)
    meta = ""
    if _number(obj.get("value")) is not None:
        meta = (f'<small>Valeur {_origin(obj.get("origin"))} · confiance {_confidence(obj.get("confidence"))}'
                f'<br>{_time(obj.get("at"))}')
        if obj.get("valid_at"):
            meta += f'<br>Valable au {_time(obj["valid_at"])}'
        meta += '</small>'
    return f'<div class="reading"><dt>{title}</dt><dd><span class="value">{_value(obj)}</span>{meta}</dd></div>'


def _evaluating(obj):
    return (obj.get("action") in ("veto", "observe") and obj.get("reason") == REFERENCE_WAIT
            and obj.get("first_veto") in (None, REFERENCE_WAIT))


def _compact_time(raw, *, with_date=False, stacked=False):
    instant = _instant(raw)
    if instant is None:
        return "Heure inconnue"
    local = instant.astimezone(PARIS) if PARIS else instant
    text = f"{local:%H:%M}"
    if stacked:
        text += f"<span>{local:%d/%m}</span>"
    elif with_date:
        text = f"{local:%d/%m} · {text}"
    return f'<time datetime="{instant.isoformat()}" title="{local:%d/%m/%Y %H:%M:%S %Z}">{text}</time>'


def _topic(obj):
    room = _text(obj.get("room"), "")
    if obj.get("local") is True:
        return f"Danfoss · {room}" if room else "Danfoss"
    return "Circuit C"


def _transition(obj):
    before, target = _number(obj.get("before_c")), _number(obj.get("target_c"))
    if before is None or target is None:
        return ""
    return f'<p class="transition">Consigne · {_formatted(before)} → {_formatted(target)} °C</p>'


def _outcome(obj):
    result = []
    start, end = _number(obj.get("start_temp")), _number(obj.get("end_temp"))
    if start is not None and end is not None:
        result.append(f"Ambiance · {_formatted(start)} → {_formatted(end)} °C")
    if _text(obj.get("evaluation"), ""):
        result.append(f'Effet · {_reason(obj["evaluation"])}')
    return '<p class="result">' + "<br>".join(result) + "</p>" if result else ""


def _explanation(obj):
    reason = _reason(obj.get("reason"), "Motif non renseigné")
    note = _text(obj.get("explanation"), "")
    if note:
        # A room reading alone does not say why the controller kept its setting.
        include_reason = (obj.get("action") in ("veto", "hold") and isinstance(obj.get("reason"), str)
                          and obj["reason"] in REASONS and reason not in note)
        reason = f"{reason} {note}" if include_reason else note
    reason = reason.replace(" °C", "\xa0°C")
    retry = obj.get("retry_after")
    next_check = (f'<p class="next">Nouvel examen possible le {_compact_time(retry, with_date=True)}</p>'
                  if _instant(retry) is not None else "")
    return f'<p class="reason">{reason}</p>{next_check}'


def _return_alerts(alerts, decision):
    cards = []
    for alert in _rows(alerts):
        if (decision.get("reason") == "quarantaine_danfoss" and decision.get("room") == alert.get("room")
            and decision.get("at") == alert.get("at")):
            continue
        values = _text(alert.get("settings"), "")
        settings = f'<p class="result">{values}</p>' if values else ""
        cards.append(f'<aside><p class="warn"><strong>{_text(alert.get("room"))} · Retour Danfoss non confirmé</strong>'
                     f' depuis le {_compact_time(alert.get("at"), with_date=True)}</p>'
                     f'<p>{_text(alert.get("explanation"))}</p>{settings}</aside>')
    return "".join(cards)


def _decision(raw, alerts=None):
    obj = _mapping(raw)
    evaluating = _evaluating(obj)
    action = _action(obj)
    warning = obj.get("action") in ("veto", "unknown") and not evaluating
    local = obj.get("local") is True
    observed, candidate = (_mapping(obj.get(key)) for key in ("observed_setting", "candidate_setting"))
    target = ""
    if not local and _number(candidate.get("value")) is not None and obj.get("action") in ("propose", "veto"):
        target = f'<p class="transition">Consigne envisagée · {_value(candidate)}</p>'
    topic = f'{_topic(obj)} · ' if local else ""
    facts = []
    if not evaluating:
        for key, title in (("first_veto", "Premier veto"), ("resume_condition", "Condition de reprise"),
                           ("alternative", "Alternative consignée")):
            if _text(obj.get(key), ""):
                facts.append(f'<div><dt>{title}</dt><dd>{_reason(obj[key])}</dd></div>')
    if _text(obj.get("explanation"), "") and obj.get("reason") and obj.get("reason") != obj.get("first_veto"):
        facts.append(f'<div><dt>Motif enregistré</dt><dd>{_reason(obj["reason"])}</dd></div>')
    progress = ""
    if evaluating:
        valid, unknown, cycles = (obj.get(k) for k in ("reference_valid_s", "reference_unknown_s", "reference_cycles"))
        if all(type(v) is int and 0 <= v <= 86400 for v in (valid, unknown, cycles)):
            progress = (f'<p>Durée validée · {valid//60} min {valid%60} s<br>'
                        f'Durée inconnue · {unknown//60} min {unknown%60} s<br>Cycles comparables · {cycles} / 3</p>')
        progress += ('<p>Cette évaluation demande au moins 45 minutes de mesures. '
                     'Avec moins de trois cycles comparables, elle peut durer jusqu’à trois heures.</p>')
    certainty = _confidence(obj.get("confidence"))
    details = _reading("Consigne observée · circuit C", observed)
    if not local and _number(candidate.get("value")) is not None:
        details += _reading("Consigne envisagée", candidate)
    status_class = ' class="warn"' if warning else ''
    return (f'<section id="decision" class="card decision" aria-label="Décision">'
            f'<div class="pair"><span>Circuit C · consigne</span><strong class="setting">{_value(observed)}</strong></div>'
            f'<h2{status_class}>{action}</h2>'
            f'<p class="tag">{topic}{_compact_time(obj.get("at"), with_date=True)}</p>'
            f'{_transition(obj) or target}{_explanation(obj)}{_outcome(obj)}'
            f'{_return_alerts(alerts, obj)}'
            '<details><summary>Détails de la décision</summary>'
            f'{progress}<dl class="facts">{"".join(facts)}</dl>'
            f'<p>Confiance {certainty} · {_time(obj.get("at"))}</p>'
            f'<dl class="measures">{details}</dl></details></section>')


def _room_measurements(row):
    obj = _mapping(row.get("temperature"))
    target = _mapping(row.get("target"))
    source = SOURCES.get(obj.get("source"), "Source inconnue")
    clock = CLOCKS.get(obj.get("clock"), "nature de l’horodatage inconnue")
    seconds = _number(row.get("source_age_s"))
    age = "Âge inconnu"
    if seconds is not None and seconds >= 0 and _number(obj.get("value")) is not None:
        age = f'Âge du relevé {_formatted(seconds)} s'
    return (f'<b>{_value(obj)}</b> · {source}<br><small>{age} · {clock} · confiance {_confidence(obj.get("confidence"))}</small>'
            f'<br><small>Consigne {_value(target)}</small>')


def _rooms(snapshot):
    rows = _rows(snapshot.get("rooms"))
    decision = _mapping(snapshot.get("decision"))
    if not rows and decision.get("room") and any(decision.get(k) for k in ("temperature", "target", "comfort_margin")):
        rows = [decision]
    if rows:
        body = []
        inventories = {"confirmed_present": "Radiateur non piloté présent", "confirmed_absent": "Absence de radiateur non piloté confirmée"}
        emissions = {"possible": "Émission passive possible", "inactive": "Émission passive inactive"}
        demands = {"heating": "Demande de chauffe", "idle": "Aucune demande de la tête"}
        for row in rows:
            margin = _mapping(row.get("comfort_margin"))
            source = _origin(margin.get("origin")) if _number(margin.get("value")) is not None else "inconnue"
            inventory = inventories.get(row.get("inventory_passive"), "Inventaire inconnu")
            emission = emissions.get(row.get("passive_emission"), "Émission passive inconnue")
            demand = demands.get(row.get("local_demand"), "Demande inconnue")
            verified = row.get("inventory_verified_at")
            recorded = f'<br><small>Inventaire vérifié le {_time(verified)}</small>' if _instant(verified) else ""
            adjacent = inventories.get(row.get("circulation_inventory"), "Inventaire inconnu")
            adjacent_emission = emissions.get(row.get("circulation_emission"), "Émission passive inconnue")
            adjacent_verified = row.get("circulation_verified_at")
            adjacent_date = f'<br>Inventaire vérifié le {_time(adjacent_verified)}' if _instant(adjacent_verified) else ""
            circulation = (f'<details><summary>Circulation associée</summary><small>{adjacent}<br>{adjacent_emission}'
                           f'{adjacent_date}</small></details>')
            measured = _mapping(row.get("temperature"))
            target = _mapping(row.get("target"))
            temp, goal = _number(measured.get("value")), _number(target.get("value"))
            level = "low" if temp is not None and goal is not None and temp < goal else ""
            call = {"heating": "Oui", "idle": "Non"}.get(row.get("local_demand"), "—")
            heat = "heat" if call == "Oui" else ""
            body.append(f'<details class="room"><summary class="room-line">'
                        f'<span>{_text(row.get("label") or row.get("room"))}</span>'
                        f'<strong class="{level}">{_value(measured)}</strong><span>{_value(target)}</span>'
                        f'<span class="{heat}">{call}</span></summary>'
                        f'<div class="room-info"><p>{_room_measurements(row)}</p>'
                        f'<p>Marge de confort · <b>{_value(margin)}</b><br><small>Origine {source} · confiance {_confidence(row.get("confidence"))}</small></p>'
                        f'<p>{demand}<br>{inventory}<br><small>{emission}</small>{recorded}</p>{circulation}</div></details>')
        content = ('<div class="room-line head"><span>Pièce</span><span>Mesure</span><span>Cible</span><span>Appel</span></div>'
                   + "".join(body) + '<p class="meta passive">Débit par radiateur et émission totale de la pièce inconnus.</p>')
    else:
        content = '<p class="empty">Aucune pièce renseignée dans le journal.</p>'
    return f'<section id="pieces" class="card"><h2>Confort par pièce</h2>{content}</section>'


def _context(snapshot):
    weather = _mapping(snapshot.get("weather"))
    energy = _mapping(snapshot.get("energy"))
    deficit = energy.get("deficit_degree_hours", energy.get("degree_hours"))
    return ('<div class="split"><section class="card" id="meteo"><h2>Météo</h2><h3 class="subhead">Température extérieure</h3><dl class="measures">'
            + _reading("Mesure extérieure", weather.get("measured_outside"))
            + _reading("Estimation extérieure", weather.get("estimated_outside"))
            + '</dl><h3 class="subhead">Rayonnement solaire horizontal</h3><dl class="measures">'
            + _reading("Rayonnement mesuré", weather.get("measured_ghi")) + _reading("Rayonnement estimé", weather.get("estimated_ghi"))
            + '</dl></section><section class="card" id="energie"><h2>Degrés-heures et fioul</h2><dl class="measures">'
            + _reading("Déficit de confort", deficit) + _reading("Dépassement de la cible", energy.get("excess_degree_hours"))
            + _reading("Durée observée", energy.get("observed_duration")) + _reading("Durée inconnue", energy.get("unknown_duration"))
            + '</dl><h3 class="subhead">Volume de fioul</h3><dl class="measures">'
            + _reading("Volume mesuré", energy.get("measured_litres")) + _reading("Volume estimé", energy.get("estimated_litres"))
            + '</dl></section></div>')


def _points(series):
    result = []
    for obj in _rows(series.get("points")):
        instant = _instant(obj.get("at"))
        if instant is not None:
            result.append((instant, _number(obj.get("value")), obj))
    for raw in series.get("gaps", []):
        instant = _instant(raw.get("at") if isinstance(raw, dict) else raw)
        if instant is not None:
            result.append((instant, None, {}))
    return sorted(result, key=lambda item: item[0])


MAX_SEGMENT_SECONDS = 15 * 60


def _chart(title, unit, tracks):
    """All traces in one plot share the extrema of their known observations."""
    series = [(name, _points(row)) for name, row in tracks]
    points = [(at, value) for _, rows in series for at, value, _ in rows if value is not None]
    caption = f'<figcaption><h3>{title}</h3></figcaption>'
    if not points:
        return f'<figure class="chart">{caption}<p class="empty">Aucune valeur horodatée.</p></figure>'

    start, end = min(at for at, _ in points), max(at for at, _ in points)
    bottom, top = min(v for _, v in points), max(v for _, v in points)
    span = (end - start).total_seconds()
    legend, paths, markers, table = [], [], [], []
    for index, (label, rows) in enumerate(series):
        track = f'track-{index}'
        known = sum(v is not None for _, v, _ in rows)
        extra = "" if known else " · aucune valeur"
        legend.append(f'<li><b aria-hidden="true" class="{track}">{"●" if not index else "◆"}</b> {label}{extra}</li>')
        previous = None
        for instant, value, obj in rows:
            if value is None:
                previous = None
                continue
            x = 60 + 390 * (instant - start).total_seconds() / span if span else 255
            y = 104 - 72 * (value - bottom) / (top - bottom) if top != bottom else 68
            if previous is not None and (instant - previous[2]).total_seconds() <= MAX_SEGMENT_SECONDS and unit != "0/1":
                paths.append(f'<path class="line {track}" d="M {previous[0]:.2f} {previous[1]:.2f} L {x:.2f} {y:.2f}"/>')
            if index == 0:
                markers.append(f'<circle class="dot {track}" cx="{x:.2f}" cy="{y:.2f}" r="3"/>')
            else:
                markers.append(f'<rect class="dot {track}" x="{x-2.6:.2f}" y="{y-2.6:.2f}" width="5.2" height="5.2" transform="rotate(45 {x:.2f} {y:.2f})"/>')
            table.append((instant, f'<tr><td>{_time(obj.get("at"))}</td><td>{label}</td><td>{_formatted(value)} {unit}</td>'
                                   f'<td>{_origin(obj.get("origin"))}</td><td>{_confidence(obj.get("confidence"))}</td></tr>'))
            previous = x, y, instant
    ticks = [(32, top), (104, bottom)] if top != bottom else [(68, top)]
    guides = "".join(f'<line class="axis" x1="58" y1="{y}" x2="452" y2="{y}"/><text x="53" y="{y+4}" text-anchor="end">{_formatted(v)}</text>' for y, v in ticks)
    shown_start = start.astimezone(PARIS) if PARIS else start
    shown_end = end.astimezone(PARIS) if PARIS else end
    axis_zone = "Paris" if PARIS else "UTC"
    dates = (f'<text x="60" y="130">{shown_start:%d/%m %H:%M}</text><text x="450" y="130" text-anchor="end">{shown_end:%d/%m %H:%M}</text>'
             if start != end else f'<text x="255" y="130" text-anchor="middle">{shown_start:%d/%m %H:%M}</text>')
    table.sort(key=lambda item: item[0])
    return (f'<figure class="chart">{caption}<ul class="legend">{"".join(legend)}</ul>'
            f'<svg viewBox="0 0 480 140" role="img" aria-label="{title} — {len(points)} valeurs horodatées, heure de référence {axis_zone}">'
            f'{guides}{"".join(paths)}{"".join(markers)}{dates}</svg><small>Heure {axis_zone} · {unit}</small>'
            f'<details><summary>Valeurs et sources ({len(points)})</summary><div class="table-wrap"><table>'
            '<thead><tr><th scope="col">Instant</th><th scope="col">Série</th><th scope="col">Valeur</th>'
            '<th scope="col">Origine</th><th scope="col">Confiance</th></tr></thead>'
            f'<tbody>{"".join(html for _, html in table)}</tbody></table></div></details></figure>')


def _charts(snapshot):
    curves = _rows(snapshot.get("curves"))
    lookup = {(row.get("id"), row.get("room")): row for row in curves if row.get("unit") == "°C"}
    rooms = list(dict.fromkeys(room for (name, room) in lookup if name in ("room_temperature", "room_target")))
    preferred_room = _mapping(snapshot.get("decision")).get("room")
    if preferred_room in rooms:
        rooms.insert(0, rooms.pop(rooms.index(preferred_room)))

    def room_plot(room):
        name = _text(room, "Pièce non renseignée")
        return _chart(f'Ambiance et consigne · {name}', "°C",
                      [("Ambiance", lookup.get(("room_temperature", room), {})),
                       ("Consigne", lookup.get(("room_target", room), {}))])

    room = rooms[0] if rooms else None
    flow = _chart("Circuit C · départ et cible d’eau", "°C",
                  [("Température de départ", lookup.get(("flow_temperature", None), {})),
                   ("Cible d’eau", lookup.get(("flow_target", None), {}))])
    main = (f'<div class="charts">{room_plot(room)}{flow}</div>'
            '<p class="meta">Les points marquent les relevés. Un segment relie deux valeurs espacées de 15 minutes au plus.</p>')
    extras = [room_plot(other) for other in rooms[1:]]
    for row in curves:
        name, room = row.get("id"), row.get("room")
        if (name, room) in lookup and (name in ("room_temperature", "room_target")
                                      or name in ("flow_temperature", "flow_target") and room is None):
            continue
        label, unit = _text(row.get("label"), "Série sans nom"), _text(row.get("unit"), "")
        if room:
            label += f' · {_text(room)}'
        extras.append(_chart(label, unit, [(label, row)]))
    if extras:
        main += (f'<details class="extra"><summary>Autres pièces et séries ({len(extras)})</summary><div class="charts">'
                 + "".join(extras) + '</div></details>')
    return main


def _receipt(raw):
    info = _mapping(raw)
    before, target = _number(info.get("before_c")), _number(info.get("target_c"))
    if before is None or target is None or info.get("status") not in ("confirmed", "applied"):
        return ""
    kind = "Restitution" if info.get("kind") == "return" else "Commande"
    status = "confirmée" if info["status"] == "confirmed" else "appliquée"
    return (f'<p class="confirm">{kind} {status} · {_formatted(before)} → {_formatted(target)} °C</p>'
            f'<small>Commande du {_compact_time(info.get("command_at"), with_date=True)}</small>')


def _timeline(snapshot):
    rows = _rows(snapshot.get("timeline"))
    rows.sort(key=lambda row: _instant(row.get("at")) or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    groups = []
    previous_trend = False
    for row in rows:
        action = row.get("action")
        label = _action(row)
        style = ' class="confirm"' if action in ("confirmed", "restored") else ""
        when = _compact_time(row.get("at"), stacked=True)
        instant = _instant(row.get("captured_at")) or _instant(row.get("at"))
        mode = snapshot.get("mode")
        if instant is not None and mode in ("replay", "local"):
            epoch = f"{instant.timestamp():.6f}".rstrip("0").rstrip(".")
            when = f'<a href="./chauffage?mode={mode}&amp;at={epoch}">{when}</a>'
        receipt = _receipt(row.get("confirmation"))
        heading = receipt or f'<strong{style}>{label}</strong>{_transition(row)}'
        alternative = _reason(row.get("alternative"), "")
        details = f'<p class="reason">Alternative · {alternative}</p>' if alternative else ""
        # Minute-by-minute updates of one trend should not bury actual orders.
        trend = (action == "observe" and row.get("reason") == "confirmation_tendance_c"
                 and not row.get("local") and not receipt)
        if not (trend and previous_trend):
            groups.append([])
        groups[-1].append(f'<li><div class="meta">{when}</div><div><p class="tag">{_topic(row)}</p>{heading}'
                          f'{_explanation(row)}{_outcome(row)}{details}</div></li>')
        previous_trend = trend
    items = []
    for group in groups:
        if len(group) == 1:
            items.append(group[0])
        else:
            items.append(group[0] + f'<li class="trend"><details><summary>Suivi de la tendance ({len(group)-1})</summary>'
                         f'<ul class="timeline">{"".join(group[1:])}</ul></details></li>')
    content = '<ul class="timeline">' + "".join(items[:5]) + '</ul>' if items else '<p class="empty">Aucun événement horodaté à afficher.</p>'
    if len(items) > 5:
        content += (f'<details><summary>Événements précédents ({len(items)-5})</summary>'
                    f'<ul class="timeline">{"".join(items[5:])}</ul></details>')
    return f'<section id="journal" class="card"><h2>Journal du chauffage</h2>{content}</section>'


def _supervised_trial(snapshot):
    trial = _mapping(snapshot.get("supervised_trial"))
    if not trial or trial.get("state") == "not_selected" and trial.get("enabled_mode") == "disabled":
        return ""
    modes = {"disabled": "Mode supervisé désactivé", "disarmed": "Essai désarmé", "armed": "Essai autorisé"}
    states = {"armed": "En attente des conditions", "disarmed": "Désarmé", "pending": "Ordre consigné, confirmation attendue",
              "active": "Palier confirmé", "returning": "Restitution en attente de confirmation", "restored": "Restitution confirmée",
              "uncertain": "État à vérifier", "manual": "Intervention externe", "not_selected": "Non sélectionné",
              "cancelled": "Autorisation annulée", "expired": "Autorisation expirée",
              "restored_history": "Restitution antérieure prouvée par le pont"}
    bridges = {"available": "Preuve du pont disponible", "unavailable": "Preuve du pont indisponible"}
    guard_states = {"idle": "Au repos", "awaiting_start": "Confirmation de départ attendue", "active": "En cours",
                    "return_pending": "Restitution due", "awaiting_return": "Relecture du retour attendue",
                    "restored": "Retour relu par le pont", "restored_history": "Relecture antérieure conservée",
                    "unverified": "Propriété à vérifier", "cancelled": "Ticket annulé avant écriture"}
    def descriptions(items):
        return "".join(f'<div><dt>{label}</dt><dd>{value}</dd></div>' for label, value in items)

    rows = [("Autorisation opérateur", modes.get(trial.get("enabled_mode"), "Inconnue")),
            ("État du coordinateur", states.get(trial.get("state"), "Inconnu")),
            ("Pont Diematic", bridges.get(trial.get("bridge"), "Preuve inconnue")),
            ("Garde d’échéance du pont", {True: "Annoncée", False: "Non annoncée"}.get(trial.get("guard_capable"), "Inconnue"))]
    stop_states = {"requested": "Demandé", "accepted": "Accepté par le pont",
                   "confirmed": "Accepté, restitution attribuée et relue"}
    if trial.get("operator_stop") in stop_states:
        rows.append(("Arrêt opérateur", stop_states[trial["operator_stop"]]))
        rows.append(("Persistance de cet arrêt au pont",
                     {True:"Confirmée",False:"Non confirmée"}.get(trial.get("stop_durable"),"Inconnue")))
    if trial.get("guard_state") in guard_states:
        rows.append(("État rapporté par le pont", guard_states[trial["guard_state"]]))
    guard_sources = {"controller_return":"Demande du coordinateur", "operator_stop":"Arrêt opérateur",
                     "bridge_deadline":"Échéance locale du pont"}
    source = trial.get("return_source")
    if source in guard_sources:
        rows.append(("Origine de la restitution attribuée", guard_sources[source]))
    elif trial.get("guard_state") in ("restored","restored_history") and trial.get("guard_source") in guard_sources:
        rows.append(("Origine du retour rapporté par le pont", guard_sources[trial["guard_source"]]))
    for key, label in (("armed_at", "Autorisation enregistrée"), ("arm_expires_at", "Expiration de l’autorisation"),
                       ("started_at", "Début de l’essai"), ("deadline", "Échéance de restitution"),
                       ("returned_at", "Retour confirmé"), ("bridge_changed_at", "Dernier changement de disponibilité du pont")):
        if trial.get(key):
            rows.append((label, _time(trial[key])))
    if trial.get("return_reason"):
        rows.append(("Motif de restitution", _reason(trial["return_reason"])))
    return (f'<section id="essai" class="card"><h2>Essai supervisé du circuit C</h2>'
            f'<dl class="facts">{descriptions(rows)}</dl><small>Observation du {_time(trial.get("observed_at"))}</small></section>')


# Fixed labels in the Meylan registry. Only the local Ingress page resolves these
# aliases. SQLite, the JSON export and synthetic examples keep generic labels.
_LOCAL_NAMES = {"Chambre 07": "Chambre Adaline", "Chambre 08": "Chambre Octave",
                "Chambre 10": "Chambre Monique", "Salle de bains": "Salle de bains Valéric"}
_LOCAL_LABEL = re.compile(r"\b(?:Chambre (?:07|08|10)|Salle de bains(?! Valéric))\b")


def _local_labels(snapshot):
    def label(value):
        if isinstance(value, str):
            return _LOCAL_LABEL.sub(lambda match: _LOCAL_NAMES[match[0]], value)
        return value

    def local(row):
        return {key: label(value) if key in ("room", "label", "explanation", "alternative", "resume_condition")
                else value for key, value in row.items()}

    view = dict(snapshot, decision=local(_mapping(snapshot.get("decision"))))
    for key in ("rooms", "timeline", "open_returns"):
        view[key] = [local(row) for row in _rows(snapshot.get(key))]
    labels = {row["room"]: row["label"] for row in view["rooms"]
              if isinstance(row.get("room"), str) and isinstance(row.get("label"), str)}
    view["curves"] = [dict(curve, room=labels.get(curve.get("room"), curve.get("room")))
                      if isinstance(curve.get("room"), str) else curve for curve in _rows(snapshot.get("curves"))]
    return view


def page(snapshot):
    """Render a complete static page. The caller selects and projects the journal."""
    snapshot = _mapping(snapshot)
    mode = snapshot.get("mode")
    if mode == "local":
        snapshot = _local_labels(snapshot)
    banner = ""
    refresh = ""
    if mode in ("local", "replay"):
        historical = snapshot.get("historical") is True
        label = "Dernier état" if historical or mode == "replay" else "Actualiser"
        refresh = f'<a class="refresh" href="./chauffage?mode={mode}">{label}</a>'
        if mode == "replay":
            banner = '<p class="replay">REJEU · Données synthétiques</p>'
        elif historical:
            banner = '<p class="replay">Historique · État à la date sélectionnée</p>'
    else:
        banner = '<p class="replay">Mode inconnu</p>'
    zone = "Paris" if PARIS else "UTC"
    stamp = snapshot.get("as_of")
    as_of = f'État du {_compact_time(stamp, with_date=True)} · {zone}' if _instant(stamp) else "État non horodaté"
    content = (
        '<!doctype html><html lang="fr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>Chauffage · Meylan</title><style>{CSS}</style></head><body>'
        f'<a class="skip" href="#decision">Aller à la décision</a><header>{banner}<div>'
        '<div class="top"><div><h1>Chauffage · Meylan</h1>'
        f'<p class="meta">{as_of}</p></div>{refresh}</div>'
        '<nav aria-label="Sections du journal"><a href="#decision">Décision</a><a href="#pieces">Pièces</a>'
        '<a href="#journal">Journal</a><a href="#analyse">Analyse</a></nav></div></header><main>'
        '<div class="overview">' + _decision(snapshot.get("decision"), snapshot.get("open_returns"))
        + _rooms(snapshot) + _supervised_trial(snapshot)
        + '</div>' + _timeline(snapshot)
        + '<details id="analyse" class="analysis"><summary>Courbes, météo et consommation</summary>'
        + f'<section id="courbes"><h2>Évolution des valeurs</h2>{_charts(snapshot)}</section>' + _context(snapshot)
        + '</details></main><footer><a href="./chauffage?mode=local">Journal local</a>'
        '<a href="./chauffage?mode=replay">Rejeu synthétique</a><a href="./technique">Technique</a></footer></body></html>')
    return content.encode("utf-8")
