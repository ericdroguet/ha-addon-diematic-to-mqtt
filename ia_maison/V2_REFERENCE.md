# IA Maison V2 — prototype hors ligne

Base 0.2.4.15. Aucun raccordement à la production. Lancer depuis ia_maison : `python -m unittest -v test_shadow_reference`.

Hypothèses expérimentales : trou maximal 6 minutes, 15 minutes fraîches après reprise, 45 minutes observées et cycles complets. Exclure les cycles chevauchant le trou. Vérifier les transitions ECS, les changements de programme et la fraîcheur sur les archives réelles. Un contexte identique aux deux extrémités ne prouve pas sa continuité. Ce prototype ne couvre que le palier jour 23 vers 22,5 °C, pas le moteur V2 complet. Revalidation des tests nécessaire avant intégration.
