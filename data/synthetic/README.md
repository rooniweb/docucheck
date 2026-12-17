# Données synthétiques

12 dossiers d'inscription 100 % fictifs pour l'évaluation bout en bout (jalon J2).
Aucune donnée personnelle réelle : chaque page porte la mention « DOCUMENT FICTIF ».

## Génération

```bash
pip install -r scripts/requirements.txt
python scripts/generate_synthetic.py                       # les 12 dossiers
python scripts/generate_synthetic.py --dossiers D03 D07    # une sélection
```

Les PDF sont produits avec `reportlab` et Pillow, de façon reproductible (mêmes octets à
chaque exécution, avec les versions de `scripts/requirements.txt`). Ils ne sont pas
versionnés : seul `verite_terrain.json` l'est.

## Structure

```
verite_terrain.json     # recette des PDF et vérité terrain (versionné)
D01/
├── formulaire.pdf      # Formulaire d'inscription
├── cni.pdf             # Pièce d'identité (spécimen fictif, numéro FICTIF-0001)
├── releve.pdf          # Relevé de notes, notes dans un tableau à grille
└── quittance.pdf       # Quittance de loyer (justificatif de domicile)
…
D12/
```

Une pièce absente du dossier (`null` dans `pieces`) n'est pas générée.

## Vérité terrain

`verite_terrain.json` suit le format de `evaluation/cases/regles_v1.json` :

- `base` : valeurs imprimées dans chaque type de pièce ;
- `cases[].pieces` : surcharges propres au dossier (`null` = pièce absente) ;
- `cases[].expected` : décision, routage et anomalies attendus pour une lecture parfaite des pièces ;
- `cases[].rendu` : pièces rendues en scan simulé (`scan_degrade`, `scan_tres_degrade`) ;
  les autres sont des PDF natifs avec couche texte.

`python -m evaluation.run --cases data/synthetic/verite_terrain.json` vérifie que ces
attentes sont cohérentes avec les règles (extractions simulées à partir des valeurs
imprimées). L'évaluation PDF → Docling → LLM → décision reste à faire.

## Cas couverts

| ID  | Dossier | Rendu | Anomalie attendue |
|-----|---------|-------|-------------------|
| D01 | Conforme | natif | — |
| D02 | Identité manquante | natif | MISSING_PIECE_IDENTITE |
| D03 | Nom incohérent (pièce d'identité) | natif | MISMATCH_NOM |
| D04 | Date de naissance incohérente | natif | MISMATCH_DATE_NAISSANCE |
| D05 | Année d'obtention future (2099) | natif | INVALID_ANNEE_DIPLOME |
| D06 | Justificatif de domicile manquant | natif | MISSING_JUSTIFICATIF_DOMICILE |
| D07 | Conforme | 4 pièces en scan dégradé | — (robustesse de l'OCR) |
| D08 | Adresse incohérente | natif | MISMATCH_ADRESSE |
| D09 | Identité et relevé manquants | natif | MISSING_PIECE_IDENTITE, MISSING_RELEVE_NOTES |
| D10 | Prénom incohérent (relevé) | natif | MISMATCH_PRENOM |
| D11 | Conforme, réservé au modèle cloud | natif | — |
| D12 | Nom incohérent (relevé) | formulaire en scan très dégradé | MISMATCH_NOM |

Aucune règle ne signale encore la lisibilité d'un scan : c'est l'objet de l'exigence F-22
(qualité d'extraction intégrée au score), prévue au jalon J2.
