# DocuCheck — Technical Requirements Document (TRD)

| | |
|---|---|
| Statut | Vivant — mis à jour à chaque jalon |
| Version | 0.2 (jalon J1) |
| Document produit associé | [PRD.md](PRD.md) |

Statuts : **Livré** (dans le dépôt, testé), **Partiel**, **Prévu** (non implémenté).

---

## 1. Architecture actuelle (après J1)

```mermaid
flowchart LR
    subgraph Entrées
        U[Client HTTP / OpenAPI] -->|POST /dossiers/upload| API
        N8N[n8n webhook] -->|POST /dossiers/submit| API
    end

    subgraph API["API FastAPI (api/)"]
        R[routers/dossiers.py<br/>routers/reviews.py]
        P[services/pipeline.py]
        DC[docling_client.py<br/>parsing + classification]
        EX[extractor.py<br/>LLM → CandidatFields]
        PV[provenance.py<br/>valeur → page/bbox/extrait]
        VR[verifier.py<br/>complétude + cohérence]
        DE[decision.py<br/>score pondéré + routage]
        ST[(store.py<br/>SQLite : dossiers + audit chaîné)]
        R --> P --> DC --> EX --> PV --> VR --> DE
        P -. événements d'audit .-> ST
        R --> ST
    end

    DC -->|REST| DOCLING[Docling Serve]
    EX -->|OpenAI-compatible| LITELLM[LiteLLM]
    LITELLM --> OLLAMA[Ollama local]
    LITELLM -.->|fallback| OPENAI[API OpenAI]

    V[Valideur] -->|GET /reviews<br/>POST /reviews/id/decision| R
    A[Auditeur] -->|GET /dossiers/id/audit| R
```

**État réel des services de la pile Docker Compose**

| Service | Rôle | Statut |
|---|---|---|
| `api` | Pipeline, file de revue, audit | **Livré** |
| `docling` | Parsing PDF + OCR (image officielle `quay.io/docling-project/docling-serve-cpu`) | **Livré** (client HTTP aligné sur l'API v1 ; non exécuté en CI) |
| `litellm` + `ollama` | Passerelle LLM, modèle local, fallback OpenAI | **Livré** (configuration ; non exécuté en CI) |
| `postgres` | Base pour n8n ; base `docucheck` créée mais **non utilisée par l'API** en J1 | Partiel |
| `n8n` | Webhook / routage | Partiel — aucun workflow versionné dans le dépôt |
| `open-webui` | Interrogation en langage naturel | Prévu — intégration RAG non faite |

## 2. Architecture cible (J4)

```mermaid
flowchart LR
    IN[Upload / webhook] --> GW[API FastAPI<br/>auth + rôles]
    GW --> Q[[File de tâches]]
    Q --> W[Workers pipeline]
    W --> DOCLING[Docling Serve]
    W --> LLM[LiteLLM → Ollama / vLLM / API]
    W --> PROF[Profils de dossiers<br/>inscription, KYC…]
    W --> PG[(PostgreSQL<br/>dossiers, audit, évaluations)]
    GW --> PG
    GW --> UI[UI de revue<br/>aperçu page + bbox]
    W -. OTel .-> OBS[Traces / métriques<br/>coût, latence, qualité]
    PG --> N8N[n8n : notifications<br/>mise en file de revue]
    EVAL[Harnais d'évaluation<br/>règles + bout en bout] --> PG
```

Évolutions principales : traitement asynchrone (le traitement est synchrone dans la requête
HTTP aujourd'hui), PostgreSQL, profils de dossiers, authentification, observabilité.

## 3. Composants

| Module | Responsabilité | Statut |
|---|---|---|
| `api/routers/dossiers.py` | Upload/submit, validation des entrées, orchestration persistance + audit, lecture des dossiers et de l'audit | Livré |
| `api/routers/reviews.py` | File de revue et décisions des valideurs | Livré (J1) |
| `api/services/pipeline.py` | Enchaîne parsing → extraction → provenance → vérification → décision ; émet les événements d'audit via un callback ; convertit les erreurs amont (HTTP, conversion Docling échouée) en `UpstreamError` | Livré |
| `api/services/docling_client.py` | Appel Docling Serve (`POST /v1/convert/file`, une option par champ multipart, sorties `json` + `text`), conversion du DoclingDocument en `ParsedDocument` (textes et cellules de tableaux avec page + bbox), classification par mots-clés ; statut `failure` / `skipped` → `DoclingConversionError` (502) | Livré |
| `api/services/extractor.py` | Prompt d'extraction, appel LiteLLM (`temperature=0`, `response_format=json_object`), validation Pydantic, mode dégradé si JSON invalide | Livré |
| `api/services/provenance.py` | Rattache chaque valeur extraite à l'élément Docling source | Livré (J1) |
| `api/services/verifier.py` | Règles de complétude, cohérence, ancrage (`CHAMP_NON_LOCALISE`) | Livré |
| `api/services/decision.py` | Score pondéré, décision, routage revue | Livré |
| `api/services/store.py` | Persistance SQLite, transitions de statut, audit chaîné | Livré (J1) |
| `evaluation/run.py` | Harnais d'évaluation de la couche règles + décision | Livré (J1) |
| `scripts/generate_synthetic.py` | Génère les 12 dossiers PDF fictifs depuis `data/synthetic/verite_terrain.json` : mise en page commune, rendu natif (reportlab, police Vera embarquée, couche texte) ou scan simulé (Pillow : page en image inclinée, floutée, tachée, JPEG ; aucune couche texte). Sortie reproductible (`invariant=1`, bruit initialisé par dossier et pièce) ; dépendances dans `scripts/requirements.txt`, hors image de l'API | Livré (J2) |
| Profils de dossiers | Description déclarative des types de dossiers | Prévu (J3) |

## 4. Modèle de données

### 4.1 Objets métier (Pydantic, `api/models/schemas.py`)

- `ParsedDocument` : sortie Docling (texte brut, éléments `{page, bbox, text}`, tableaux, latence).
  Les éléments viennent de `json_content.texts` et des cellules de `json_content.tables` ; la
  bbox est `[l, t, r, b]` en points, ramenée à une origine en haut à gauche (Docling exprime
  souvent les bbox des PDF depuis le bas de la page) ; elle est omise si la hauteur de page manque.
- `CandidatFields` : champs extraits (nom, prénom, date de naissance, adresse, diplôme…).
- `FieldEvidence` *(J1)* : `{champ, valeur, piece, found, page, bbox, extrait}`.
- `DocumentExtraction` : champs + métadonnées LLM (modèle, tokens, coût, latence) + `evidence[]`.
- `Anomalie` : `{code, message, severity ∈ error|warning|info, piece, page, champ, evidence[]}`.
- `DossierReport` : décision, confiance, seuil appliqué, anomalies, extractions, métriques.
- `DossierSummary`, `AuditEvent`, `AuditTrail`, `ReviewDecisionRequest` *(J1)*.

### 4.2 Statuts de workflow

Le **statut** (où en est le dossier) est distinct de la **décision** (conforme / incomplet / à vérifier).

```mermaid
stateDiagram-v2
    [*] --> recu : réception
    recu --> traite_auto : confiance ≥ seuil et décision ≠ a_verifier
    recu --> en_attente_revue : confiance < seuil ou décision = a_verifier
    recu --> erreur : échec Docling / LLM / interne
    en_attente_revue --> revu : décision du valideur (transition atomique)
    traite_auto --> [*]
    revu --> [*]
```

### 4.3 Tables (SQLite en J1, schéma portable vers PostgreSQL)

```sql
dossiers(dossier_id PK, status, decision_auto, confidence, decision_finale,
         reviewer, candidat_nom, report_json, created_at, updated_at)

audit_events(seq PK autoincrement, dossier_id, timestamp, actor, action,
             details JSON, prev_hash, hash)
```

Le rapport complet est stocké en JSON (`report_json`) : il évolue vite et n'est pas requêté
champ par champ en J1. Les colonnes requêtées (statut, confiance) sont dénormalisées.

## 5. API

| Méthode | Route | Description | Codes |
|---|---|---|---|
| POST | `/dossiers/upload` | Multipart : PDF + `dossier_id` optionnel | 200, 409 doublon, 413 trop gros, 415 non PDF, 422 id/nombre invalide, 502 amont (service injoignable ou conversion Docling échouée), 500 |
| POST | `/dossiers/submit` | JSON : chemins de fichiers **sous `DATA_DIR`** | 200, 400 chemin refusé/introuvable, 409, 422, 502, 500 |
| GET | `/dossiers` | Liste, filtre `status`, pagination `limit`/`offset` | 200 |
| GET | `/dossiers/{id}` | Résumé + rapport | 200, 404 |
| GET | `/dossiers/{id}/audit` | Événements + `chain_valid` | 200, 404 |
| GET | `/reviews` | File de revue (confiance croissante) | 200 |
| POST | `/reviews/{id}/decision` | `{reviewer, decision, comment}` | 200, 404, 409 déjà révisé, 422 dérogation sans commentaire |
| GET | `/dossiers/health` | Vivacité | 200 |

Contrat complet : OpenAPI généré par FastAPI (`/docs`).

## 6. Piste d'audit

- **Append-only** : l'application n'expose aucune modification ni suppression d'événement.
- **Chaînage** : `hash = SHA-256(prev_hash | dossier_id | timestamp | actor | action | details_json)`,
  `prev_hash` du premier événement = 64 zéros. Une chaîne par dossier, ce qui permet de
  vérifier un dossier sans relire tout l'historique.
- **Contenu** : réception (nom + SHA-256 de chaque pièce), parsing (type, nb d'éléments,
  latence), extraction (modèle, tokens, coût, latence, SHA-256 de la réponse brute du modèle,
  nombre de champs localisés / non localisés), vérification (codes d'anomalies), décision
  (score, seuil, signaux), mise en file ou décision automatique, revue (acteur
  `reviewer:<id>`, décision auto vs finale, dérogation, commentaire), erreurs.
- **Limite assumée** : le chaînage rend une altération *détectable*, pas *impossible* : un
  acteur ayant un accès en écriture à la base peut recalculer toute une chaîne. Prévu (J4) :
  ancrage périodique du dernier hash hors de la base (journal externe ou stockage WORM),
  droits en écriture restreints au service.
- **Limite assumée** : en J1, l'identité du valideur est **déclarative** (champ `reviewer`),
  faute d'authentification. Elle deviendra l'identité authentifiée en J4.

## 7. Provenance des valeurs

Approche déterministe, sans appel LLM supplémentaire : normalisation (casse, accents,
ponctuation légère, espaces), génération de variantes de formatage (dates `dd/mm/yyyy`,
`dd-mm-yyyy`, ISO… ; décimales point/virgule), recherche dans les éléments Docling — textes puis
cellules de tableaux (donne page + bbox) —, puis repli sur le texte brut (extrait sans position).

Une valeur introuvable produit `found=false` et une anomalie `CHAMP_NON_LOCALISE` de niveau
`info`. Elle n'influence pas encore le score : son taux de faux positifs (reformulations
légitimes par le LLM, OCR imparfait) doit d'abord être mesuré en J2.

Limites : correspondance par sous-chaîne (une valeur très courte peut matcher un mot sans
rapport) ; pas de correspondance approximative (distance d'édition) — prévu si les mesures J2
le justifient.

## 8. Décision et routage

Signaux booléens pondérés : complet (0,40), cohérent (0,35), sans erreur (0,15), sans
avertissement (0,10). Décision `conforme` si score ≥ seuil et aucune erreur ; `incomplet` si
une pièce manque ; sinon `a_verifier`. Revue humaine si score < seuil **ou** décision
`a_verifier` (correctif J1 révélé par le harnais : une erreur isolée laissait un score de 0,85
sans revue).

Le score n'est pas une probabilité calibrée. Sa calibration sur données d'évaluation est
prévue (J2).

## 9. Extensibilité vers d'autres types de dossiers (prévu, J3)

Aujourd'hui, les pièces requises, les champs et les règles sont codés pour l'inscription
(`_REQUIRED_TYPES`, `_FIELD_HINTS`, fonctions du vérificateur). Conception cible :

- Un **profil de dossier** déclaratif (YAML validé par Pydantic) : pièces requises et leurs
  indices de classification, schéma des champs à extraire par pièce, liste de règles
  paramétrées (`same_value(champ, pièces)`, `not_in_future(champ)`, `required(pièce)`…), poids
  et seuil de confiance.
- Un **registre de règles** Python réutilisables, référencées par nom dans le profil.
- Le profil `inscription` reproduit le comportement actuel (garanti par les tests existants
  et le harnais) ; un profil d'exemple `kyc_generique` (identité + justificatif de domicile +
  justificatif de revenus) démontre l'extension.
- Le profil appliqué et sa version sont tracés dans la piste d'audit.

## 10. Choix techniques

| Choix | Justification | Alternative écartée |
|---|---|---|
| Docling Serve en conteneur | Parsing PDF natifs + OCR, sortie structurée avec positions (nécessaires à la provenance), auto-hébergeable | Service OCR cloud : données personnelles hors du périmètre maîtrisé |
| LiteLLM comme passerelle | Une seule interface OpenAI-compatible pour Ollama, vLLM, OpenAI ; fallback et suivi de coût | Clients SDK multiples dans le code |
| Extraction JSON + validation Pydantic | Sortie typée, erreurs détectées, mode dégradé explicite | Texte libre parsé par regex |
| Règles métier en Python pur | Déterministes, testables sans modèle, explicables au valideur | Faire décider le LLM : non auditable |
| Provenance déterministe | Coût nul, reproductible, pas de nouvelle source d'hallucination | Demander au LLM de citer sa source : citation elle-même à vérifier |
| SQLite en J1 | Zéro dépendance, fichier unique sur le volume `data/`, tests rapides ; interface `DossierStore` isolée pour migrer | PostgreSQL dès J1 : plus d'infrastructure pour un pilote mono-instance |
| Audit chaîné par hash | Détection d'altération simple et vérifiable par un tiers | Simple table de logs : altération indétectable |
| Harnais sur extractions simulées d'abord | Mesure la logique métier sans GPU ni API ; exécutable en CI | Uniquement bout en bout : lent, coûteux, non exécutable en CI |

## 11. Sécurité et données personnelles

**En place (J1)**

- Validation des entrées : `dossier_id` restreint à `[A-Za-z0-9_-]{1,64}` ; noms de fichiers
  réduits à leur nom de base et assainis ; signature `%PDF-` vérifiée ; taille par fichier
  (`MAX_UPLOAD_MB`) et nombre de fichiers (`MAX_FILES_PER_DOSSIER`) bornés.
- `/dossiers/submit` refuse tout chemin hors de `DATA_DIR` (pas de lecture arbitraire du
  système de fichiers).
- Erreurs 5xx génériques : aucun message d'exception ni URL interne renvoyé au client.
- Requêtes SQL paramétrées.
- Données de test 100 % fictives ; aucun secret dans le code (`.env` ignoré par git).

**Écarts connus — prévus en J4**

- Aucune authentification ni contrôle d'accès sur l'API (identité du valideur déclarative).
- CORS ouvert (`allow_origins=["*"]`).
- Identifiants par défaut dans `docker-compose.yml` et `.env.example` (PostgreSQL, n8n,
  clé maître LiteLLM) : à remplacer par des secrets en déploiement.
- Pièces stockées en clair sur le volume `data/uploads` ; pas de politique de rétention ni de purge.
- Les rapports contiennent des données personnelles extraites ; l'accès à la base doit être
  restreint. L'envoi de pièces à une API LLM externe (fallback OpenAI) doit être une décision
  explicite de l'exploitant (désactivé si `OPENAI_API_KEY` est vide).

## 12. Observabilité

- **Livré** : par dossier, latence totale / Docling / LLM, tokens, coût, modèle(s), pages ;
  ces valeurs sont dans le rapport et dans les événements d'audit. Logs applicatifs des
  erreurs amont et internes.
- **Prévu (J4)** : traces OpenTelemetry par étape, métriques agrégées (p50/p95, coût moyen,
  taux d'automatisation, taux de dérogation, taux de champs non localisés), tableau de bord.

## 13. Stratégie de tests et d'évaluation

| Niveau | Contenu | Dépendances externes |
|---|---|---|
| Unitaires | Règles (`test_verifier`), décision (`test_decision`), provenance (`test_provenance`), store + chaîne d'audit (`test_store`) | Aucune |
| Client Docling | Requête multipart envoyée à `/v1/convert/file` ; lecture d'une réponse au format Docling Serve v1 (fixture dont le `json_content` est construit avec docling-core 2.110, schéma DoclingDocument 1.13.0) ; bbox, textes de repli, statuts d'échec (`test_docling_client`) | Aucune : transport HTTP simulé (`httpx.MockTransport`) |
| Intégration API | Upload → rapport → file → revue → audit ; erreurs (415, 413, 409, 422, 400, 502) ; assainissement des noms (`test_api`) | Aucune : Docling et LLM simulés par monkeypatch |
| Évaluation règles | `python -m evaluation.run` ; garde-fou CI : zéro acceptation automatique à tort (`test_evaluation`) | Aucune |
| Jeu PDF synthétique | Vérité terrain cohérente avec les règles (12/12 cas, aucune acceptation automatique à tort) ; génération : pièces présentes ou absentes, signature `%PDF-`, texte des pièces natives lu par pypdf et classé dans le bon type par `_classify_type`, valeurs imprimées, scans sans couche texte, sortie identique d'une exécution à l'autre (`test_synthetic`) | reportlab, Pillow, pypdf (`scripts/requirements.txt`) ; tests ignorés s'ils manquent |
| Évaluation bout en bout | PDF synthétiques → Docling → LLM → décision, par modèle | Prévu (J2) — nécessite la pile Docker et un modèle |

La CI GitHub Actions exécute ruff (`api/`, `tests/`, `evaluation/`, `scripts/`), pytest avec les
dépendances du générateur et le harnais (résultat publié dans le résumé du job), puis construit
l'image Docker.

## 14. Déploiement

- `docker compose up` lance l'ensemble de la pile ; l'API lit sa configuration dans
  l'environnement (`api/core/config.py`) : `CONFIDENCE_THRESHOLD`, `DATA_DIR`, `STORE_PATH`,
  `MAX_UPLOAD_MB`, `MAX_FILES_PER_DOSSIER`, URLs Docling/LiteLLM, modèle.
- La base SQLite (`data/docucheck.db`) et les pièces (`data/uploads/`) vivent sur le volume
  `./data` monté dans le conteneur ; ils sont ignorés par git.
- GPU optionnel (Ollama / vLLM), voir README.
- Limite J1 : SQLite + traitement synchrone ⇒ **une seule instance de l'API**. Le passage à
  plusieurs instances exige PostgreSQL et une file de tâches (J4).

## 15. Risques techniques

| Risque | Impact | Mitigation |
|---|---|---|
| Classification de pièces par mots-clés fragile | Faux « pièce manquante » | Score bas ⇒ revue ; classification par profil (J3), éventuellement par LLM |
| Traitement synchrone long (OCR + LLM par pièce) | Timeouts HTTP sur gros dossiers | File de tâches + statut `recu` déjà en place (J4) |
| Score non calibré | Seuil arbitraire | Mesures J2, suivi du taux de dérogation |
| Provenance par sous-chaîne | Faux « localisé » sur valeurs courtes | Mesure J2 ; correspondance restreinte au voisinage du libellé si nécessaire |
| Altération de la base par un administrateur | Audit réécrit | Ancrage externe des hash (J4) |
| Dérive de versions des images `latest` (Docling, LiteLLM, n8n…) | Comportement non reproductible | Épingler les versions d'images (J4) |
| Évolution du format de réponse de Docling Serve | Texte vide ⇒ pièces classées « inconnu » ⇒ faux « incomplet » | Test sur une réponse au format officiel (`test_docling_client`) ; exécution réelle prévue en J2 |

## 16. Limites connues (J1)

- Pas d'exécution réelle de Docling ni d'un LLM dans les tests : ces intégrations sont
  simulées. Le client Docling suit le format documenté de l'API v1 mais n'a pas encore été
  exécuté contre un serveur réel. Aucune mesure de précision d'extraction, de coût ou de
  latence réelle n'a encore été faite.
- Le jeu `regles_v1` (14 cas) est petit et étiqueté par l'auteur des règles.
- Les 12 dossiers PDF synthétiques existent (générés à la demande, non versionnés) mais n'ont
  pas encore été traités par Docling ni par un LLM. Leurs scans sont simulés ; les dégradations
  n'ont pas été calibrées sur de vrais scans. Leurs étiquettes décrivent une lecture parfaite
  des pièces : aucune règle ne signale encore la lisibilité d'un scan (F-22).
