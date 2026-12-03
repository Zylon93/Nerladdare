# Nedladdare

Ladda ner videor från YouTube och tusentals andra sajter till hemservern. Du kan dela länkar direkt från mobilen.

## Installera i Dockhand

1. Skapa en ny stack i Dockhand som heter **nedladdare**.
2. Välj att hämta den från Git-repot (privat repo: lägg in din GitHub-token). Compose-filen heter `compose.yml`.
3. Ändra vid behov mappen för nedladdningar i `compose.yml` (`./downloads:/downloads`). Peka den gärna mot en mapp som Glimt eller en mediaserver kan läsa.
4. Starta stacken. Första bygget tar några minuter.
5. Testa på `http://<serverns-ip>:8089`.

## HTTPS via Tailscale (krävs för Dela-menyn)

Android visar bara appen i Dela-menyn om den är installerad från en HTTPS-adress. Kör på servern (byt `tailscale` mot namnet på din Tailscale-container):

```sh
docker exec tailscale tailscale serve --bg --https=8089 http://127.0.0.1:8089
```

Öppna sedan `https://hemmet.<ditt-tailnet>.ts.net:8089` i Chrome på mobilen.
(Tailscale-containern måste köras med `network_mode: host` för att nå porten. Det gör den om panelen redan fungerar på samma sätt.)

## Lägg till på mobilen

1. Öppna adressen ovan i Chrome.
2. Välj ⋮ → **Lägg till på startskärmen** → **Installera**.
3. Nu finns **Nedladdare** i Dela-menyn i YouTube, TikTok, webbläsaren och andra appar.

## Använda

- **Dela → Nedladdare**, eller klistra in en länk och tryck **Hämta info**.
- Välj **Bästa / 1080p / 720p / Bara ljud (mp3)**.
- När videon är klar trycker du **Spara i mobilen**. Filen ligger kvar på servern tills du trycker **Radera**.

## Bra att veta

- yt-dlp uppdateras automatiskt varje gång containern startar och därefter en gång per dygn. Om en sajt slutar fungera kan du starta om stacken.
- Sajter som kräver inloggning eller åldersverifiering: ladda upp en `cookies.txt` under ⚙ Inställningar.
- Tjänster med kopieringsskydd (Netflix, Viaplay, Disney+ m.fl.) går inte att ladda ner.
- Appen har ingen egen inloggning. Exponera den inte mot internet, använd bara Tailscale.

## Utveckling

```sh
python3 -m unittest discover -s tests -v   # tester (bara standardbiblioteket)
DOWNLOAD_DIR=./downloads python3 -m app.server
```
