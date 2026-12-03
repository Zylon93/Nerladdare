# Nedladdare – design

## Syfte
Pontus vill kunna ladda ner i princip vilken video som helst från webben (YouTube, vuxensajter, sociala medier m.m.) smidigt från sin Android-mobil. Appen ska kännas som en egen app, inte ett terminalverktyg.

## Mål
- Dela en länk från valfri app (Dela → Nedladdare) eller klistra in den.
- Se titel + miniatyr, välj kvalitet, ladda ner.
- Filen sparas på servern och kan även hämtas till mobilen med en knapp.
- Fungerar fortsatt när sajter ändras (yt-dlp hålls uppdaterad automatiskt).

## Icke-mål
- Ingen åtkomst från internet – bara via Tailscale (som Hemmet-panelen).
- DRM-skyddade tjänster (Netflix, Viaplay, Disney+ m.fl.) stöds inte; det går inte med yt-dlp.
- Ingen egen inloggning/användarhantering (Tailscale räcker).

## Anti-mål
- Att Pontus måste in i terminalen för att uppdatera eller felsöka.
- Att nedladdningar slutar fungera efter några veckor för att yt-dlp är gammal.

## Begränsningar
- Körs som Docker-stack i Dockhand på Fujitsu-servern (DietPi), port 8089 (8088, 9000, 3000, 3001, 7000 upptagna).
- HTTPS via Tailscale krävs för att appen ska kunna installeras och dyka upp i Dela-menyn.

## Approaches (övervägda)
1. MeTube (färdig) – snabbast, men inget eget utseende/flöde.
2. **Egen webbapp på servern (vald av Pontus)** – PWA med Dela-mål, panelens stil, auto-uppdaterad yt-dlp.
3. Native Android-app – tungt eftersom yt-dlp är Python; Seal finns redan.

## Hur (Claudes förslag, ej bekräftat av Pontus)
- Backend: Python (FastAPI) + yt-dlp + ffmpeg. Enkel kö, en nedladdning åt gången, progress till webbsidan.
- Frontend: installerbar webbapp (PWA) med `share_target` så den syns i Androids Dela-meny.
- Kvalitetsval: Bästa / 1080p / 720p / Bara ljud (mp3).
- Lista över nedladdningar med progress, knapparna "Spara i mobilen" och "Radera".
- Filer i en monterad mapp `/downloads` på servern (kan användas av Glimt/annat). Ligger kvar tills de raderas.
- yt-dlp uppdateras vid varje start och en gång per dygn.
- Valfritt: ladda upp cookies-fil i inställningar för sajter som kräver inloggning/åldersverifiering.
- Kod i eget privat GitHub-repo, deployas som stack "nedladdare" i Dockhand.

## Lämnas till byggaren
Exakt UI-detaljer i panelens stil, felmeddelanden, hur kön visas.
