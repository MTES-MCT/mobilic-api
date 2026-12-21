# Scalingo Review Apps

Une review app éphémère est déployée à la demande sur Scalingo pour une PR ouverte, en lançant un script depuis sa machine, côté back-end **et** côté front-end, avec crosslink automatique des URLs.

## Prérequis

### Côté Scalingo

Rien à faire : les deux apps parents `mobilic-staging` et `mobilic-api-staging` ont déjà l'intégration GitHub, la feature Review Apps est disponible dès lors. L'auto-création à l'ouverture de PR doit rester désactivée (état par défaut, à vérifier avec `scalingo --app <parent> integration-link` : `Automatic deployment of review apps: ✘`) : `.scripts/review-app.sh` pilote la création manuellement.

Le déploiement continu de `master` vers staging passe par CircleCI (voir `.circleci/config.yml`), indépendant de l'intégration Scalingo — donc pas impacté.

### Sur sa machine

- [`gh`](https://cli.github.com/) installée et authentifiée (`gh auth login` ou `GH_TOKEN`).
- [`scalingo`](https://cli.scalingo.com/) installée et authentifiée (`scalingo login`), avec un compte ayant accès aux 2 apps parents.
- Le repo `mobilic` (front-end) checkouté : le script vit dans `.scripts/review-app.sh` côté front-end, y compris pour une PR back-end.

### Pour une PR liée (recommandé)

- Utiliser le **même nom de branche** dans les 2 repos si la feature touche back-end et front-end. Sinon le matching automatique ne se fait pas et la partie manquante retombe sur staging.

## Déclenchement

Le script se lance depuis la racine du repo `mobilic` (front-end). La PR doit déjà être ouverte.

**PR front-end** (avec ou sans PR back-end liée), depuis la branche de la PR :

```sh
bash .scripts/review-app.sh
```

La PR et la branche sont détectées automatiquement. Pour les préciser : `bash .scripts/review-app.sh <numéro PR front> <branche>`.

**PR back-end seule**, en précisant le numéro de PR et la branche :

```sh
TRIGGER_SIDE=back bash .scripts/review-app.sh <numéro PR back> <branche>
```

Le script ajoute les URLs des review apps en tête de la description de la PR. Il est idempotent : on peut le relancer sans risque, par exemple si la PR de l'autre repo est ouverte après coup. Les URLs déjà présentes dans la description ne sont alors pas mises à jour : supprimer le bloc (y compris le commentaire `<!-- review-app-link -->`) avant de relancer pour le régénérer.

Cleanup : Scalingo détruit la review app à la fermeture / merge de la PR (natif), il n'y a rien à lancer.

## Cas back-only ou front-only

Le script cherche la PR sibling dans l'autre repo par **nom de branche exact**. Si absente, la partie manquante pointe vers l'app parent staging :

| PR front | PR back | Front review app | Back review app | Bindings                                       |
| -------- | ------- | ---------------- | --------------- | ---------------------------------------------- |
| oui      | oui     | oui              | oui             | crosslink complet                              |
| oui      | non     | oui              | non             | front → `mobilic-api-staging`                  |
| non      | oui     | non              | oui             | back `FRONTEND_URL` = `mobilic-staging`        |

## Configuration de la review app

- **Données** : au premier déploiement, `bin/review-app-first-deploy.sh` copie la DB de staging (`pg_dump` / `pg_restore`) dans l'addon PostgreSQL propre à la review app, puis applique les migrations de la PR (`flask db upgrade`). La copie est tout ou rien : à la moindre erreur, rien n'est restauré et le déploiement échoue. Pour gagner du temps, certaines tables sont copiées vides (structure seule, liste `EMPTY_TABLES` du script) : emails, notifications, exports, logs, archive anonymisée (`anon_*`) et abonnements push.
  - **Prérequis** : la variable `PARENT_DATABASE_URL` doit être définie sur `mobilic-api-staging`, avec l'URL de sa DB pour un **utilisateur PostgreSQL en lecture seule**. Scalingo la recopie dans les review apps : ce compte garantit qu'aucune review app ne peut modifier la DB de staging.
  - **Garde-fous** : le script s'arrête si `PARENT_DATABASE_URL` est absente, si elle désigne la DB de la review app, ou si `DATABASE_URL` ne pointe pas sur la DB de la review app (les migrations partiraient ailleurs).
- **Emails et Brevo désactivés par défaut** (`DISABLE_EMAIL=1`, `BREVO_API_KEY=""`, `MAILJET_API_KEY=""`). Pour tester un envoi de mail ou la sync Brevo, écraser à chaud via `scalingo --app <review-app> env-set DISABLE_EMAIL=0 BREVO_API_KEY=xxx` (ou depuis le dashboard). Les variables sont lues au runtime, Scalingo redéploie automatiquement.

## Limitations connues

- **OAuth FranceConnect / AgentConnect** : les flows OAuth ne fonctionnent pas sur une review app car les redirect URIs doivent être whitelistées côté provider et ne peuvent pas l'être pour une URL éphémère. Tester ces parcours en local ou sur staging.
