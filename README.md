# Viral Hindi Documentary Bot — V3 (12–15+ Min + Real Motion + Embers + xfade)

## V3 Me Kya Upgrade Hua Hai
1. **12–15+ Minute Chapter-by-Chapter Long Script Engine**: Pehle 8 chapters ka outline banta hai, phir har chapter ke liye alag Gemini call me 10 detailed beats (80 beats total) likhe jate hain — script kabhi chhoti nahi padti aur `gemini-3.5-flash-lite` / `gemini-3.8-flash` pre-configured hain.
2. **Real Motion HD Stock Clips + AI Art Mix**: Free **Pexels API** / **Pixabay API** se atmospheric real-motion HD videos (aag, ghode, badal, ancient ruins) aur baki beats par **Pollinations Flux** cinematic historical AI art automatically mix hota hai.
3. **Moving Golden Dust & Fire Embers Overlay**: `src/particles.py` pehli run me ek reusable 1080p animated embers/dust video (`assets/embers_overlay.mp4`) banata hai jo poori documentary par cinematic screen-blend hota hai.
4. **RAM-Safe Smooth `xfade` Transitions**: Har chapter ke andar `dissolve` / `smoothleft` / `smoothright` transitions aur chapters ke beech dramatic `fadeblack` xfade + exact synced Hindi subtitles.

## Quick Setup
1. Apni purani `.env` file aur `assets/bgm.mp3` is folder me copy kar lo.
2. Real-motion stock clips ke liye `.env` me free **`PEXELS_API_KEY`** (https://www.pexels.com/api/) ya **`PIXABAY_API_KEY`** (https://pixabay.com/api/docs/) add kar lo (optional — na daalo toh AI art par fallback kar lega).
3. Pehle 2-minute fast quality test chalao:
   ```bash
   python main.py --fast-test --skip-upload
   ```
4. Quality pasand aaye toh full 12–15 minute documentary chalao:
   ```bash
   python main.py --skip-upload
   ```
