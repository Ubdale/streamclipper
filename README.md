# StreamClipper

Paste a stream link. It finds the strongest moments, makes captioned vertical clips, and posts them to your YouTube and Instagram. It runs on your own server and needs no paid service.

## 1. Install

On the Linux server (4 GB RAM or more is best):

    unzip streamclipper.zip && cd streamclipper
    sudo bash install.sh                  # free address made from your server's IP
    sudo bash install.sh clips.you.com    # or your own domain

It prints the panel address, username and password. To change the login, edit `APP_USERNAME` and `APP_PASSWORD` in `.env`, then run `docker compose up -d`. If another web server already uses ports 80/443, it changes nothing there and prints the nginx lines to add.

## 2. Connect YouTube (once)

1. At console.cloud.google.com create a project and enable **YouTube Data API v3**.
2. Under **Google Auth Platform**, set the audience to External. In Branding, use `https://YOUR-ADDRESS/about` as the home page and `https://YOUR-ADDRESS/privacy` as the privacy policy.
3. Press **Publish app**. In "Testing" mode, Google signs you out every 7 days.
4. Create an OAuth client of type **Web application**. The panel shows the redirect address to use.
5. Paste the client ID and secret into the panel and press **Save and connect**. Google warns that the app is unverified, because it is your private app.

## 3. Connect Instagram (once)

1. The Instagram account must be a professional (Business or Creator) account. Some guides say only Business works for posting, so pick Business if you can.
2. At developers.facebook.com create an app, add Instagram with **API setup with Instagram login**, and add your account to the app.
3. Under **Set up Instagram business login > Business login settings**, add the redirect address the panel shows.
4. Paste the Instagram app ID and Instagram app secret into the panel and press **Save and connect**. You log in on Instagram's own page, and the connection renews itself.

After this one-time setup, reconnecting is a single button.

## Run it on your own computer

With Docker running, create `.env` with `APP_USERNAME=admin`, `APP_PASSWORD=` (12 characters or more) and `PUBLIC_URL=http://localhost:8080`, then:

    docker compose up -d --build

Open http://localhost:8080. Stop it with `docker compose down`.

## What posts by itself

| Stream | What happens |
|---|---|
| Your connected YouTube channel | Posts |
| A channel on your "Channels I may clip" list | Posts |
| A YouTube video marked Creative Commons | Posts, with credit and licence |
| Anything else | Clips are made, and wait for you to confirm you have the rights |

Each clip goes to YouTube as private first. After YouTube has checked it, the clip becomes public and then goes to Instagram. If YouTube rejects or blocks it, it goes nowhere.

**Limits:** YouTube's API does not show ordinary Content ID claims that only take the ad money, and claims can arrive later. No software can promise zero claims. Clipping content you have rights to, without music, is what prevents them.

## If something fails

- **"Sign in to confirm you're not a bot"**: YouTube often says this to servers. For your own streams, you can save your browser's cookies as `data/cookies.txt`, though YouTube may restrict an account used this way. The surest way is **Upload a video** in the panel, which never contacts YouTube for the video.
- **Transcribing is slow**: set `WHISPER_MODEL=base` in `.env`, then `docker compose up -d`.
- **Logs**: `docker compose logs -f app`

Streams over 45 minutes are transcribed only around their 12 strongest stretches.
