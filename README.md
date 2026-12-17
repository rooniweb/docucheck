# DocuCheck — Contrôle automatisé de dossiers d'inscription

[![CI](https://github.com/rooniweb/docucheck/actions/workflows/ci.yml/badge.svg)](https://github.com/rooniweb/docucheck/actions/workflows/ci.yml)
[![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

Pipeline IA de bout en bout pour contrôler des dossiers d'inscription dans un établissement d'enseignement supérieur : parsing documentaire (PDF natifs + scannés), extraction LLM structurée, vérification par règles métier, décision confiance-seuil et rapport d'anomalies.

Depuis le jalon J1 : **file de validation humaine** des cas douteux, **piste d'audit chaînée** (qui, quoi, quand) et **provenance** de chaque valeur jusqu'à l'extrait source (pièce, page, position). Voir [Évolutions et roadmap](#évolutions-et-roadmap).

---

## Architecture

![Architecture de DocuCheck](docs/schema-architecture.svg)

<sub>Schéma modifiable : ouvrir <code>docs/schema-architecture.excalidraw</code> sur <a href="https://excalidraw.com">excalidraw.com</a>.</sub>

Chaque décision automatique est traçable jusqu'à l'extrait source ; tout dossier douteux passe par un valideur humain avant d'être clos.

---

## Lancement en une commande

```bash
cp .env.example .env
docker compose up
```

| Service       | URL locale                   | Usage                                |
|---------------|------------------------------|--------------------------------------|
| API FastAPI   | http://localhost:8000/docs   | Soumettre un dossier, lire le rapport|
| n8n           | http://localhost:5678        | Webhook + routage                    |
| Open WebUI    | http://localhost:3000        | Interroger les dossiers en langage naturel |
| Docling UI    | http://localhost:5001/ui     | Tester le parsing seul               |
| LiteLLM       | http://localhost:4000        | Passerelle LLM                       |

> **GPU (optionnel)** : décommentez la section `deploy.resources` dans `docker-compose.yml` pour Ollama, et la section `vllm` dans `litellm/config.yaml` pour vLLM.

---

## API : revue humaine et audit (J1)

| Méthode | Route | Usage |
|---|---|---|
| POST | `/dossiers/upload` | Soumettre les PDF d'un dossier (multipart) |
| GET | `/dossiers?status=en_attente_revue` | Lister les dossiers par statut |
| GET | `/dossiers/{id}` | Rapport complet : anomalies avec provenance (pièce, page, extrait) |
| GET | `/reviews` | File de revue, dossiers les moins confiants en premier |
| POST | `/reviews/{id}/decision` | Décision du valideur — commentaire obligatoire s'il contredit la décision automatique |
| GET | `/dossiers/{id}/audit` | Piste d'audit + `chain_valid` (détection d'altération) |

```bash
cd data/synthetic/D03   # dossier fictif, voir « Données synthétiques »
curl -F dossier_id=D03 -F files=@formulaire.pdf -F files=@cni.pdf \
     -F files=@releve.pdf -F files=@quittance.pdf http://localhost:8000/dossiers/upload
curl http://localhost:8000/reviews
curl -X POST http://localhost:8000/reviews/D03/decision -H 'Content-Type: application/json' \
     -d '{"reviewer": "agent1", "decision": "conforme", "comment": "Nom d'"'"'usage vérifié"}'
curl http://localhost:8000/dossiers/D03/audit
```

> L'identité du valideur est déclarative en J1 : l'API n'a pas encore d'authentification (prévue en J4).

---

## Données synthétiques

12 dossiers d'inscription entièrement fictifs (44 pièces PDF), générés à la demande :

```bash
pip install -r scripts/requirements.txt
python scripts/generate_synthetic.py      # → data/synthetic/D01/ … D12/ (formulaire, cni, releve, quittance)
```

La recette et la vérité terrain sont le même fichier, [`data/synthetic/verite_terrain.json`](data/synthetic/verite_terrain.json) : valeurs imprimées dans chaque pièce, pièces absentes, résultat attendu, pièces rendues en scan. Les pièces natives ont une couche texte ; les scans simulés (inclinaison, flou, taches, JPEG compressé) n'en ont pas et passent par l'OCR de Docling. La génération est reproductible à l'octet près ; les PDF ne sont pas versionnés.

| Cas | Description | Anomalie attendue |
|-----|-------------|-------------------|
| D01 | Dossier parfait | Aucune |
| D02 | Pièce d'identité manquante | `MISSING_PIECE_IDENTITE` |
| D03 | Nom différent entre formulaire et CNI | `MISMATCH_NOM` |
| D04 | Date de naissance incohérente | `MISMATCH_DATE_NAISSANCE` |
| D05 | Relevé avec année future | `INVALID_ANNEE_DIPLOME` |
| D06 | Justificatif de domicile absent | `MISSING_JUSTIFICATIF_DOMICILE` |
| D07 | Dossier parfait, 4 pièces en scan dégradé | Aucune dans le contenu ; teste la robustesse de l'OCR |
| D08 | Adresse différente formulaire/domicile | `MISMATCH_ADRESSE` |
| D09 | Identité et relevé manquants | `MISSING_PIECE_IDENTITE`, `MISSING_RELEVE_NOTES` |
| D10 | Prénom différent entre pièces | `MISMATCH_PRENOM` |
| D11 | Dossier parfait, réservé au modèle cloud | Aucune |
| D12 | Formulaire en scan très dégradé + nom incohérent | `MISMATCH_NOM` |

Les anomalies attendues sont celles d'une lecture parfaite des pièces. Aucune règle ne signale encore la lisibilité d'un scan (signal prévu au jalon J2, exigence F-22). `python -m evaluation.run --cases data/synthetic/verite_terrain.json` vérifie que ces attentes sont cohérentes avec les règles ; ce contrôle ne mesure ni l'OCR ni le LLM.

---

## Résultats d'évaluation

### Couche vérification + décision (mesurée)

```bash
python -m evaluation.run            # rapport Markdown ; --json chemin.json pour l'export
```

Le harnais rejoue 14 cas synthétiques (`evaluation/cases/regles_v1.json`, dont 4 variantes d'écriture) à partir d'**extractions simulées** : il ne mesure ni l'OCR ni le LLM. À sa première exécution, il a révélé deux défauts, corrigés depuis : un dossier « à vérifier » pouvait échapper à la revue humaine, et des variantes d'écriture d'un même nom (accents, tirets, espaces) produisaient de fausses incohérences. Sur ce jeu, tous les cas sont désormais corrects et aucun dossier non conforme n'est accepté sans revue (garde-fou vérifié en CI). Ce jeu, petit et étiqueté par l'auteur des règles, sert de test de non-régression ; détails dans [docs/PRD.md](docs/PRD.md#81-mesures-disponibles).

### Bout en bout (PDF → décision)

> *À mesurer au jalon J2. Les PDF synthétiques et leur vérité terrain existent (voir [Données synthétiques](#données-synthétiques)) ; aucun dossier n'a encore été traité par Docling et un LLM réels.*

### Classement des dossiers

| Métrique | Ollama/Qwen3.5-2B | OpenAI GPT-6 Luna |
|----------|----------------|--------------------|
| Taux de bonne décision | — | — |
| Précision extraction nom | — | — |
| Rappel anomalies | — | — |

### Coût et latence (par dossier, 4 pièces)

| Métrique | Ollama local | GPT-6 Luna API |
|----------|-------------|-----------------|
| Latence totale | — | — |
| Latence Docling / page | — | — |
| Coût tokens | 0 € | — |

*Les colonnes seront remplies avec les mesures réelles lors de la mise en service.*

---

## Stack technique

| Couche | Technologie | Rôle |
|--------|-------------|------|
| Parsing | [Docling Serve](https://github.com/DS4SD/docling) | PDF natifs + OCR, JSON structuré |
| LLM gateway | [LiteLLM](https://github.com/BerriAI/litellm) | Bascule Ollama ↔ OpenAI, suivi coûts |
| LLM local | [Ollama](https://ollama.com/) + Qwen3.5-2B | Inférence sans GPU obligatoire |
| LLM cloud | OpenAI GPT-6 Luna | Fallback et comparatif |
| Orchestration | [n8n](https://n8n.io/) | Webhook, routing, alertes |
| API | FastAPI + Pydantic v2 | Service Python, schémas validés |
| Décision | Règles pondérées en Python (`decision.py`) | Score de confiance, routage vers la revue humaine |
| UI NL | [Open WebUI](https://github.com/open-webui/open-webui) | Interrogation en langage naturel |
| Infra | Docker Compose | Déploiement local + Linux |
| CI | GitHub Actions | Tests + build image |

---

## Tests

```bash
pip install -r api/requirements.txt -r scripts/requirements.txt pytest pytest-asyncio
pytest tests/ -v
```

Les tests se lancent hors conteneur : l'image de l'API ne contient que `api/` et ses dépendances d'exécution (ni `tests/`, ni pytest).

Les tests ne nécessitent **ni LLM ni Docling** : règles (`test_verifier.py`), décision (`test_decision.py`), provenance (`test_provenance.py`), stockage et chaîne d'audit (`test_store.py`), harnais d'évaluation (`test_evaluation.py`), client Docling Serve (`test_docling_client.py` : requête multipart et lecture d'une réponse au format de l'API v1, fixture construite avec docling-core), dossiers PDF synthétiques (`test_synthetic.py` : vérité terrain cohérente avec les règles, pièces présentes ou absentes, texte lu par pypdf et classé dans le bon type, scans sans couche texte, génération reproductible ; ignorés sans `scripts/requirements.txt`) et parcours API complet avec Docling et le LLM simulés (`test_api.py` : upload → file de revue → décision → audit, cas d'erreur).

---

## Limites connues

- **vLLM** : non testé (machine de dev sans GPU NVIDIA). La configuration est documentée dans `litellm/config.yaml` ; l'activation nécessite une machine avec driver CUDA.
- **Docling OCR** : la précision dépend de la qualité du scan. Les PDFs très dégradés (< 150 dpi) peuvent produire des extractions partielles.
- **Docling Serve** : le client suit le format documenté de l'API v1 (`/v1/convert/file`, sorties JSON + texte) et il est testé sur une réponse construite avec docling-core, mais il n'a pas encore été exécuté contre un serveur Docling réel (prévu au jalon J2).
- **Données synthétiques uniquement** : aucune donnée réelle n'a été utilisée. Les scans de D07 et D12 sont simulés (inclinaison, flou, taches, compression JPEG) ; ces dégradations n'ont pas été calibrées sur de vrais scans.
- **Open WebUI** : l'interrogation NL des dossiers traités suppose une intégration RAG (pipeline à connecter) — non finalisée dans cette version.
- **Persistance** : SQLite (`data/docucheck.db`) en J1, donc une seule instance de l'API ; PostgreSQL prévu en J4.
- **Sécurité** : pas encore d'authentification sur l'API, CORS ouvert, identifiants par défaut dans `docker-compose.yml` — à durcir avant tout usage hors démonstration (voir [docs/TRD.md](docs/TRD.md#11-sécurité-et-données-personnelles)).

---

## Évolutions et roadmap

Le cadrage produit et technique est décrit dans :

- [docs/PRD.md](docs/PRD.md) — problème, utilisateurs, exigences MoSCoW, critères d'acceptation, métriques de succès ;
- [docs/TRD.md](docs/TRD.md) — architecture actuelle et cible, modèle de données, API, sécurité, tests, risques.

| Jalon | Contenu | Statut |
|---|---|---|
| J0 — Socle | Pipeline Docling → LLM → règles → décision, API, Docker Compose, CI | Livré |
| J1 — Confiance et traçabilité | File de revue humaine avec seuil, piste d'audit chaînée, provenance des champs, robustesse API, harnais d'évaluation des règles | Livré |
| J2 — Évaluation bout en bout | Client Docling aligné sur l'API v1 de Docling Serve (fait) ; 12 dossiers PDF synthétiques avec vérité terrain, natifs et scans simulés (fait) ; évaluation PDF → décision, précision d'extraction, coût et latence mesurés par modèle (à faire) | Partiel |
| J3 — Extensibilité | Profils de dossiers déclaratifs (inscription, KYC générique) | Prévu |
| J4 — Production | Authentification et rôles, PostgreSQL, rétention, OpenTelemetry | Prévu |

---

## Structure du projet

```
docucheck/
├── api/                  # Service FastAPI
│   ├── core/config.py    # Paramètres (pydantic-settings)
│   ├── models/schemas.py # Types Pydantic
│   ├── routers/          # Endpoints REST : dossiers, reviews (revue humaine)
│   └── services/         # Pipeline : docling_client, extractor, provenance, verifier,
│                         #   decision, store (SQLite + audit chaîné)
├── litellm/config.yaml   # Passerelle LLM (Ollama + OpenAI)
├── data/synthetic/       # Vérité terrain des 12 dossiers fictifs (PDF générés, non versionnés)
├── docs/                 # PRD.md, TRD.md, schéma d'architecture (.excalidraw + .svg)
├── evaluation/           # Harnais d'évaluation + cas synthétiques
├── scripts/              # generate_synthetic.py (PDF fictifs), init-db.sh
├── tests/                # Tests pytest (règles, décision, provenance, audit, client Docling,
│                         #   dossiers synthétiques, API)
│   └── fixtures/         # Réponse au format Docling Serve v1 (relevé fictif)
├── .github/workflows/    # CI (tests + build Docker)
├── docker-compose.yml    # Stack complète
└── .env.example
```

---

## Licence

MIT — voir [LICENSE](LICENSE).
