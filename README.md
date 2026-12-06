# ROCKS GUILD BOT STORE — Clean Wispbyte Build

## Wispbyte startup
- Startup file: `app.py`
- Startup command: `python app.py`
- Python: 3.10 or newer
- Install dependencies: `pip install -r requirements.txt`

Upload the ZIP, extract it, and ensure `app.py`, `requirements.txt`, and `.env` are directly inside the server's root `container` folder (not inside another nested folder).

## Environment
Copy `.env.example` to `.env`, then add your Telegram bot token. The supplied admin ID and UPI VPA are prefilled in the example. Keep `.env` private.

## Features included
- English-only bot messages and buttons
- Up to 7 required channels, public or private
- Telegram membership verification
- Five verified referrals earn one credit, which adds four free Guild Bot slots
- ₹10 paid flow with QR, UTR submission, and manual admin approval/rejection
- User payment and guild request history
- Admin commands: `/admin`, `/addchannel`, `/removechannel`, `/setprice`, `/setowner`, `/stats`, `/pending`
- India server selection, Guild ID and screenshot collection, admin notification

## Add a required channel
Make the bot an administrator in the channel, then send:
`/addchannel -1001234567890 | Channel Name | https://t.me/channelname | public`

For a private channel, use a valid private invite link and the numeric chat ID:
`/addchannel -1001234567890 | Private Channel | https://t.me/+INVITECODE | private`

## Important limitations
1. UPI address is not printed in bot text, but a UPI QR contains the payment address in encoded form. A payment app may reveal it after scanning.
2. Guild launch is NOT falsely marked as automatic. This build collects the India server, Guild ID and screenshot, then forwards the request to the admin. Automatic in-game deployment requires a confirmed, working provider API and its exact documented request format. Do not add guessed API endpoints or keys.
3. Telegram bots cannot independently add themselves to a Free Fire guild unless an authorized game/provider integration supports that action.
4. A pending private-channel join request is not membership. The user must be approved and then pass `getChatMember` verification.
5. Test with a private test channel and a small test payment before public release.
