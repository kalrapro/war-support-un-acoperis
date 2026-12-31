# play-publisher

Agent Claude Code (`.claude/agents/play-publisher.md`) + script (`play_publish.py`) pentru publicarea aplicațiilor Android în Google Play prin Android Publisher API v3.

## Configurare unică (manuală, în contul de developer Play)

API-ul Google Play nu acceptă autentificare cu utilizator și parolă; accesul se face cu un cont de serviciu invitat în Play Console.

1. Google Cloud Console → proiect nou → activează **Google Play Android Developer API**.
2. IAM & Admin → Service Accounts → creează cont de serviciu → Keys → Add key → JSON. Descarcă fișierul.
3. Play Console → Users and permissions → Invite new users → adresa contului de serviciu (`...@...iam.gserviceaccount.com`) → permisiuni pe aplicație: *Release to production, exclude devices, and use Play App Signing*, *Release apps to testing tracks*, *Manage store presence*.
4. Pentru fiecare aplicație nouă: creeaz-o în Play Console (API-ul nu poate crea aplicații), completează App content (politică de confidențialitate, Data safety, content rating, public țintă) și încarcă manual primul AAB pe un track. După aceea, toate release-urile se pot face din agent.

Conturile personale de developer create după noiembrie 2023 trebuie să ruleze un test închis cu minimum 12 testeri timp de 14 zile înainte de a primi acces la producție.

## Variabile de mediu

| Variabilă | Conținut |
|---|---|
| `PLAY_SERVICE_ACCOUNT_JSON` | calea către cheia JSON sau conținutul ei |
| `ANDROID_KEYSTORE_FILE` | calea către keystore-ul de upload |
| `ANDROID_KEYSTORE_PASSWORD`, `ANDROID_KEY_ALIAS`, `ANDROID_KEY_PASSWORD` | datele de semnare |

Cheia JSON și keystore-ul nu se comit; `.secrets/` este în `.gitignore`.

## Utilizare

Prin agent: „publică aplicația din `<cale>` pe internal” / „promovează în producție la 20%”.

Direct:

```bash
pip install -r tools/play-publisher/requirements.txt
P=tools/play-publisher/play_publish.py
python3 $P check   --package ro.exemplu.app
python3 $P build   --project cale/proiect --version-code 12 --version-name 1.2.0
python3 $P publish --package ro.exemplu.app --file app-release.aab --track internal --notes ro="Remedieri."
python3 $P promote --package ro.exemplu.app --from internal --to production --rollout 0.2
python3 $P rollout --package ro.exemplu.app --fraction 1
python3 $P listing --package ro.exemplu.app --lang ro --short "Descriere scurtă"
```

`--validate-only` validează la Play fără commit. Tipuri de proiect recunoscute la `build`: Gradle nativ, Flutter, Capacitor, React Native.
