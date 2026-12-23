# 🎬 Trakt Watch History Viewer

<div align="center">

A modern Flask web application to view, search, and analyze your Trakt.tv watch history locally with powerful filtering, personal ratings, and beautiful poster thumbnails.

[![Python 3.8+](https://img.shields.io/badge/python-3.8+-blue.svg)](https://www.python.org/downloads/)
[![Flask](https://img.shields.io/badge/flask-3.0+-green.svg)](https://flask.palletsprojects.com/)

</div>

## ✨ Features

- 📺 **Complete Watch History** - View all your movies & TV episodes from Trakt.tv
- 🎯 **Advanced Filtering** - Filter by genre, actor, media type, time period, and release year
- 🎭 **Actors** - Browse every actor you've watched and open their titles
- 🏷️ **Genres** - Browse movies and shows by genre
- 🎞️ **Title Pages** - Every movie and show has its own page with who watched it, ratings, cast, trailer and similar titles
- 🔎 **Search Engine Friendly** - Own titles, descriptions, link previews and structured data per page, plus a sitemap
- 💡 **Recommendations** - Trakt's picks for the primary user on the home page (needs a Trakt login on the site)
- 🍿 **Stremio Addon** - Recommendation catalogs for Stremio from the site's own Trakt app, so no extra app slot
- 🔍 **Smart Search** - Search across titles, actors, and years instantly
- ⭐ **Personal Ratings** - Display your ratings from Trakt on each poster
- 🖼️ **Beautiful Posters** - High-quality poster thumbnails from RatingPosterDB
- 📊 **Statistics** - Watch analytics and insights
- 🎨 **Modern UI** - Colour-bar design with one colour per person, light and dark themes
- ⚡ **Fast Performance** - Local caching with smart update strategies

## 📋 Requirements

- Python 3.8 or higher
- Trakt.tv account (free)
- A Trakt API app ([create one here](https://developer.trakt.tv/apps), free)
- (Optional) RatingPosterDB API key for poster thumbnails

## 🚀 Quick Start

### 1. Clone and Setup

```bash
# Clone the repository
git clone https://github.com/YOUR_USERNAME/trakt-history.git
cd trakt-history

# Create virtual environment
python3 -m venv .venv
source .venv/bin/activate  # On Windows: .venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt
```

### 2. Configure Trakt API

**Get your API credentials:**
1. Open [My Apps](https://developer.trakt.tv/apps) on Trakt's developer portal and connect your GitHub account (required, no VIP needed)
2. Create a **Development** app with the redirect URI `https://your-site/auth/trakt/callback` (add `http://localhost:5000/auth/trakt/callback` for local testing)
3. Invite every other user who should be able to log in as a **Member** of the app (up to 16)
4. Copy the **Client ID**. New apps have no client secret; login uses PKCE and doesn't need one

Trakt deletes apps that go 30 days without use. The scheduler's ratings sync counts as use.

**Configure environment:**

```bash
# Copy the example environment file
cp .env.example .env

# Edit .env with your favorite editor
nano .env  # or vim, code, etc.
```

Add your credentials to `.env`:

```bash
TRAKT_CLIENT_ID=your_client_id_here
TRAKT_REDIRECT_URI=https://your-site/auth/trakt/callback
FLASK_SECRET=your_random_secret_key_here
CACHE_DURATION=3600
PORT=5000
FLASK_DEBUG=1

# Optional: RatingPosterDB API key for poster thumbnails
RPDB_API_KEY=your_rpdb_key_here  # Get from https://ratingposterdb.com/
```

### 3. Authenticate with Trakt

```bash
python authenticate.py
```

This will:
1. Open your browser to Trakt's authorization page
2. Display a code to enter on the Trakt website
3. Wait for your authorization
4. Save your access token to `trakt.json`

### 4. Fetch Your Watch History

```bash
# Fast update (recommended for first run)
python scripts/update_trakt_local.py --no-cast --no-enrichment

# Or with poster thumbnails (if you have RPDB API key)
python scripts/update_trakt_local.py --no-cast --no-enrichment
```

This will download your complete watch history and generate the local database.

### 5. Run the Application

```bash
python app.py
```

Visit **http://localhost:5000** in your browser! 🎉

## 📱 Usage

### Update Your Watch History

The app provides multiple ways to update your data:

**Option 1: Web Interface (Fastest)**
- Log in with Trakt, then use **Refresh data** at the bottom of the page
- Uses quick update mode (`--no-cast --no-enrichment`)
- Takes ~30-60 seconds (fast machines) or ~1-2 minutes (Raspberry Pi)

**Option 2: Command Line**

```bash
# Fastest: Quick update without cast/enrichment
python scripts/update_trakt_local.py --no-cast --no-enrichment

# Faster: With show enrichment (genres, year) but no cast
python scripts/update_trakt_local.py --no-cast

# Full: Complete data with cast and enrichment (5-10 minutes)
python scripts/update_trakt_local.py

# Force refresh: Reprocess all data even if unchanged
python scripts/update_trakt_local.py --force

# Skip images: Don't download poster thumbnails
python scripts/update_trakt_local.py --no-images

# Limit items: Process only first N items (for testing)
python scripts/update_trakt_local.py --limit 50
```

**Performance Guide:**
| Mode | Time (Intel/AMD) | Time (Raspberry Pi) | API Calls |
|------|------------------|---------------------|-----------|
| `--no-cast --no-enrichment` | 30-60s | 1-2 min | ~3-5 |
| `--no-cast` | 2-3 min | 3-5 min | ~15-20 |
| Full mode | 5-10 min | 10-15 min | ~100+ |

### Browse Your History

Navigate to `http://localhost:5000` to explore your watch history with:
- **Filters**: Genre, actor, year, media type, time period
- **Search**: Find content by title, actor, or year
- **Sorting**: Sort by watch date, title, or rating
- **Pagination**: Navigate through your complete history

## 🍿 Stremio Addon

Every user who has logged in on the site gets a personal Stremio addon. Open
**Stremio** next to your name on the site (`/stremio`) and press *Install in
Stremio*, or paste the manifest URL into Stremio's addon search. The URL holds a
secret key, so keep it private.

The catalogs leave out everything you have watched:

- **Trakt Recommended** (movies and series) - Trakt's personal recommendations
- **Because you watched X** - Trakt's related titles for your 3 latest movies and 2 latest shows
- **AI: <theme>** and **AI: <loved titles>** (movies) - themed lists Claude picks
  from your ratings and history, plus lists from only the titles you loved and liked
  (rated 7-10), once a day. Made with the Claude Code command line when it is installed
  and logged in, which uses a Claude subscription (Pro is enough) instead of API credits;
  otherwise with the API when `ANTHROPIC_API_KEY` is set. `AI_BACKEND` forces one,
  `AI_MODEL` picks the model (default `claude-opus-5-5`)

They are rebuilt with each scheduled history update and reuse the site's Trakt
app, which also stops other addons (like Watchly) from needing a second app.
Build them by hand with `python3 stremio_catalogs.py <username> [--ai]`.

Stremio keeps catalog names from install time, so new catalogs and names only
show after a reinstall. With `STREMIO_AUTH_KEY` (the authKey of a Stremio login)
in `.env`, each rebuild that changes them updates the primary user's installed
addon in their Stremio account instead, and the apps pick it up on their next
sync. With `NUVIO_EMAIL` and `NUVIO_PASSWORD`, it does the same in the primary
user's Nuvio account, installing the addon there if it is missing. Catalog
contents update without either.

## 🖥️ Running as a Service (Linux)

To run the app automatically on system startup:

### 1. Copy and Configure Service File

```bash
# Copy the example service file
cp trakt-app.service.example trakt-app.service

# Edit with your username and paths
nano trakt-app.service
```

Update these values in the service file:
- Replace `username` with your actual username
- Update paths to match your installation directory

Example for user `john` with app in `/home/john/trakt-history`:
```ini
[Service]
User=john
WorkingDirectory=/home/john/trakt-history
Environment="PATH=/home/john/trakt-history/.venv/bin"
ExecStart=/home/john/trakt-history/.venv/bin/python /home/john/trakt-history/app.py
```

### 2. Install and Enable Service

```bash
# Copy service file to systemd
sudo cp trakt-app.service /etc/systemd/system/

# Reload systemd
sudo systemctl daemon-reload

# Enable service to start on boot
sudo systemctl enable trakt-app.service

# Start the service now
sudo systemctl start trakt-app.service

# Check status
sudo systemctl status trakt-app.service
```

### 3. Service Management

```bash
# View logs
sudo journalctl -u trakt-app.service -f

# Restart service
sudo systemctl restart trakt-app.service

# Stop service
sudo systemctl stop trakt-app.service

# Disable service
sudo systemctl disable trakt-app.service
```

## ⏰ Automatic Updates (Scheduler Service)

The scheduler (`scheduler.py`) runs `scripts/update_trakt_local.py` every 4 hours for your
`PRIMARY_USER` and each of your `ADDITIONAL_USERS`, keeping your local history fresh without
manual refreshes. It runs as its **own** systemd service, independent of `trakt-app.service` —
you can run either or both. Output goes to the systemd journal and to `scheduler.log`.

### 1. Set the users to update in `.env`

```bash
PRIMARY_USER=your_username        # account updated by default
ADDITIONAL_USERS=friend1,friend2  # optional, comma-separated public Trakt users
```

### 2. Copy and Configure the Service File

```bash
# Copy the example service file
cp trakt-scheduler.service.example trakt-scheduler.service

# Edit with your username and paths
nano trakt-scheduler.service
```

Set `User=` and the three `/home/<user>/...` paths to match your installation, exactly as you
did for `trakt-app.service`.

### 3. Install and Enable Service

```bash
# Copy service file to systemd
sudo cp trakt-scheduler.service /etc/systemd/system/

# Reload systemd
sudo systemctl daemon-reload

# Enable service to start on boot
sudo systemctl enable trakt-scheduler.service

# Start the service now
sudo systemctl start trakt-scheduler.service

# Check status
sudo systemctl status trakt-scheduler.service
```

### 4. Service Management

```bash
# Follow the service logs (live)
sudo journalctl -u trakt-scheduler.service -f

# Follow the detailed scheduler log
tail -f scheduler.log

# Restart / stop / disable
sudo systemctl restart trakt-scheduler.service
sudo systemctl stop trakt-scheduler.service
sudo systemctl disable trakt-scheduler.service
```

> **Note:** The first update runs as soon as the service starts. To update at any other time,
> run `python scripts/update_trakt_local.py --user <name>` or click **🔄 Refresh** in the web UI.

## 📁 Project Structure

```
trakt-history/
├── app.py                          # Main Flask application
├── authenticate.py                 # Trakt OAuth authentication script
├── main.py                         # Trakt API wrapper module
├── scheduler.py                    # Auto-update scheduler (every 4 hours)
├── requirements.txt                # Python dependencies
├── .env.example                    # Environment variables template
├── .env                            # Your environment config (not in git)
├── trakt.json                      # OAuth token (generated, not in git)
├── trakt-app.service.example       # Web app systemd service template
├── trakt-scheduler.service.example # Scheduler systemd service template
├── templates/
│   ├── index.html                  # Main web interface
│   ├── title.html                  # Page of one movie or show
│   └── 404.html                    # Page not found
├── scripts/
│   └── update_trakt_local.py       # Data fetcher and processor
└── _data/                          # Generated data (not in git)
    ├── trakt_history.json          # Processed watch history
    └── trakt_raw.json              # Raw API response cache
```

## 🛠️ API Endpoints

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/` | GET | Main web interface |
| `/movie/<slug>`, `/show/<slug>` | GET | One movie or show: who watched it, ratings, cast and trailer |
| `/sitemap.xml`, `/robots.txt` | GET | For search engines |
| `/api/history` | GET | JSON API with filtering/pagination |
| `/refresh` | POST | Trigger data update from Trakt (logged-in users, with the CSRF token) |
| `/raw` | GET | View raw cached data (debugging; logged-in users) |

**Query Parameters for `/api/history`:**
- `page` - Page number (default: 1)
- `per_page` - Items per page (default: 24)
- `search` - Search query
- `genre` - Filter by genre
- `actor` - Filter by actor name
- `type` - Filter by media type (movie/episode)
- `period` - Time period filter
- `year` - Release year filter

## 🔧 Configuration Options

Edit `.env` to customize behavior:

```bash
# Trakt API (required)
TRAKT_CLIENT_ID=your_client_id
TRAKT_CLIENT_SECRET=your_client_secret

# Flask app (required)
FLASK_SECRET=random_secret_key_here
PORT=5000                    # Web server port
FLASK_DEBUG=1                # Enable debug mode (0 for production)

# Caching
CACHE_DURATION=3600          # Cache duration in seconds (1 hour)

# Scheduler (used by trakt-scheduler.service)
PRIMARY_USER=your_username   # account updated by default
ADDITIONAL_USERS=user1,user2 # optional, comma-separated public Trakt users

# RatingPosterDB (optional)
RPDB_API_KEY=your_key        # For poster thumbnails
```

## 🎨 Features in Detail

### Personal Ratings
Every configured user's Trakt ratings are shown next to their watches. They are synced on each scheduler run, when a user logs in, or by hand with `python trakt_ratings.py [username]`. A user's ratings must be public unless they have logged in on the site.

Configured users can **Log in with Trakt** and rate the titles in their own history; the rating is saved to their Trakt account and shown immediately. An episode without its own rating shows its show's rating.

### Poster Thumbnails
High-quality poster images are loaded directly from RatingPosterDB CDN when you provide an API key. The app generates optimized image URLs for fast loading without local storage.

### Smart Caching
- Raw API responses cached for 1 hour (configurable)
- Processed data stored locally in JSON format
- Poster URLs generated once and cached in data
- Fast subsequent loads

### Responsive Design
Plain CSS (`static/css/site.css`), no framework; adapts to any screen size and to light or dark mode.

## 🐛 Troubleshooting

**Authentication fails:**
- `client not found`: Trakt deleted the app; create a new one and update `TRAKT_CLIENT_ID`
- `TRAKT_REDIRECT_URI` must match the app's redirect URI exactly
- Users other than the app's owner must be Members of the Development app
- Free Trakt accounts can connect one community app at a time

**No posters showing:**
- Check if you have RPDB_API_KEY in `.env`
- Run update script without `--no-images` flag
- Verify your RPDB API key is valid at https://ratingposterdb.com/

**Service won't start:**
- Check service status: `sudo systemctl status trakt-app.service`
- View logs: `sudo journalctl -u trakt-app.service -n 50`
- Verify paths in service file match your installation
- Ensure virtual environment is activated when testing manually

**Slow updates:**
- Use `--no-cast --no-enrichment` for fastest updates
- Enable caching (default)
- Consider running full updates less frequently

## 📝 Notes

- Data is fetched fresh on `/refresh` and cached locally
- The `_data/` directory is excluded from git (contains your personal data)
- First update takes longer to download all watch history
- Subsequent updates only fetch new items
- Use `--force` flag to reprocess all data

## 📄 License

This project is licensed under the MIT License - see the LICENSE file for details.

## 🙏 Acknowledgments

- [Trakt.tv](https://trakt.tv) - Watch history tracking
- [RatingPosterDB](https://ratingposterdb.com) - High-quality poster images
- [Flask](https://flask.palletsprojects.com/) - Web framework
