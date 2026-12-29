# claude-dashboard

A local web panel for everything you do with Claude Code: every project on one screen, what has stalled, what is next, which articles wait for publication, and a chat with Claude on any project. It runs on your Mac and can be opened from an Android phone over Tailscale.

[Русская версия](README.ru.md)

## What it shows

Each project in the Claude Code memory directory (`project_*.md`, listed in `MEMORY.md`) becomes a card with the time of the last update, open tasks, unpublished articles, open issues, the share of the roadmap that is done, a plain-language retelling of the last change (written by `claude -p --model haiku`) and the next step. A card gets a red border when the project has not been updated for 14 days; **Продлить** (extend) hides the border for another 14 days.

The project details show what the project is, the last update, what is next, links, the Claude sessions that worked on it and the roadmap. Checkmarks and new items are written straight into the project's `BACKLOG.md`, so the panel and Claude sessions share one file.

**Открыть проект** (open project) switches Terminal.app to the tab where a Claude session for the project is running, or opens a new one asked to collect what is done and what is next.

**Чат с Claude** talks to Claude about the project. If a session runs in a Terminal tab, the panel shows its transcript and types the message into that tab; otherwise it runs `claude -p --resume` in the background and writes to the same transcript. A dot on the chat button marks an answer you have not read yet.

The page has four tabs. **Проекты** (projects) holds the blocks below, each of which can be switched off in the header:

- **Limits**, on top of every tab: the 5-hour and weekly usage of each Claude account, of Codex and of Kimi, with the time until each window resets.
- **В фокусе сегодня** (today's focus), on top of both tabs: a ☆ on a project, an article or an aeman task adds it here, and your own tasks are typed in directly. Items are checked off and reordered by dragging; unfinished ones carry over to the next day, done ones leave after a day.
- **Статьи** (articles): unpublished articles and longreads from every roadmap, sorted into ready, in progress and planned by how the roadmap line describes them.
- **Код** (code) and **Бизнес и медиа** (business and media): project cards, split by the section of `MEMORY.md` a project is listed in; a project can be moved by hand.

**Задачи aeman** lists your open tasks on an aeman board, grouped by its colour zones. aeman keeps the board in a git repository; the panel keeps a shallow clone and pulls it every 5 minutes with the `gh` credentials. Any task or article can be removed from the panel with ×.

**Статьи** (articles) is an editor for articles that Claude writes. It lists every article from the roadmaps with its stage (idea, draft, review, edits with the model, ready, published), its Russian and English versions and the sites it is published on. The editor shows the raw Markdown with all its markup, as Sublime Text does, and the images under the lines that reference them. You edit in place, and the file is saved as you type. Select a fragment to comment on it; **Отправить правки нейросети** sends every new comment as a task file to the Claude session that last wrote the article, so the session that knows the article makes the edits. An empty English tab offers a translation, with an option to retake the screenshots. **Опубликовать** publishes to the ticked sites (Habr, OpenNet, Medium, dev.to, LinkedIn, the aenix.io and cozystack.io blogs or a site you describe); the English site marked canonical goes first, and the others link to it. The **OpenNet** tab holds a separate Russian news item for opennet.ru: written in the third person, with a link to the published article as its source and in the site's own markup (`[[url text]]` for links, `**` for list items, `++` for subheadings). Claude builds it from the article on request, you edit it in the tab, and publishing fills the OpenNet form before Habr, with the release page or the project site as the source; the captcha and the final click stay with you.

Several articles can share one card as a **series**. Put a `series.json` in a folder inside the project; the panel finds it by itself or by the roadmap line that names the folder:

```json
{
  "title": "The netes series",
  "lang": "en",
  "sites": ["linkedin", "medium", "devto"],
  "articles": [
    {"tab": "Tatarnetes", "path": "tatarnetes/article.md"},
    {"tab": "Sheeternetes", "path": "sheeternetes/article.md"}
  ]
}
```

The card counts the articles at each stage and shows where each one is published, and the editor has a tab per article instead of the RU/EN switch. Every article keeps its own text, comments, stage and publications, and **Опубликовать** starts with the sites of the series ticked. Paths are relative to `series.json` and must lead to `.md` files inside the project folder; a file that does not exist yet gets a tab too. `lang` is `ru` (the default) or `en`; the codes for `sites` are `habr`, `opennet`, `medium`, `devto`, `linkedin`, `aenix`, `cozystack` and `other`. Mistakes in the file are shown on the card.

**Финансы** (finance) keeps personal money in order with about five minutes a week. Once a week the **Сверка недели** (weekly check-in) asks for the balance of every account, the prices of securities without a ticker and, if you did not record operations one by one, the week's spending as one sum per category. The panel then compares how much the money on the accounts changed with what was recorded and books the difference as unrecorded spending, so the figures stay close to reality even when you write little down. The **Финансы** tab is marked with a dot when the check-in is due.

On top of that the tab shows net worth over time with and without a stake in a private company, income and spending by month, this month's spending by category against the monthly budgets, the payments of the next weeks and the load of recurring payments for a year, purchase goals with the sum to put aside each month, how much you need to earn to reach every goal in time (with tax and an emergency fund of a chosen number of months), and a forecast of money on the accounts for a year. Accounts hold several currencies, converted at daily rates from open.er-api.com; securities with a Yahoo Finance ticker update their price themselves. A stake in a private company is valued by annual revenue times a multiple, by the last round or by your own figure, minus a discount for illiquidity.

The search bar on top sends questions to Claude: whether you can afford a purchase, what the money went to, when the goals will be reached, a chart of anything in the data. Claude runs as `claude -p` with access only to the finance command line tool (`finance.py`), web search and web pages; it can also record operations, accounts and goals when asked in plain words, and every write first copies the database. Charts in answers are drawn by the panel from a ```` ```chart ```` block. The data lives in `~/.claude-dashboard/finance/finance.db` (readable only by you) with a daily copy in `backups/`, never in the repository.

## Phone

When the Mac has a Tailscale address (`100.64.0.0/10`), the server also listens on it. Requests there need a device token that a phone gets once by scanning a single-use pairing QR code in the **Телефон** window; tokens are stored hashed and can be revoked there. The [Android app](https://github.com/tym83/claude-dashboard-android) shows the same panel and notifies you when Claude finishes an answer.

## Run

```sh
python3 server.py                 # http://127.0.0.1:7733
scripts/install-launchd.sh        # start it at login
```

`install-launchd.sh` copies every `CLAUDE_DASH_*` variable exported in the shell into the login agent, so set them before running it.

Requirements: macOS with Terminal.app, Python 3.11+, `git`, `gh` (signed in) and `claude`. No third-party Python packages. On the first **Открыть проект** macOS asks to allow Python to control Terminal.

## Where the data comes from

| Source | Used for |
| --- | --- |
| `~/.claude/projects/<home>/memory/` | projects, descriptions, sections, open or closed status |
| `BACKLOG.md` in the project's `home:` folder | the roadmap, next step and articles; checkmarks are written back |
| folders mentioned in memory | git history (your own commits) |
| GitHub via `gh` | repositories, pushes and issues |
| `~/.claude/projects/*/*.jsonl` | which sessions worked on which project, chat transcripts |
| `~/.claude/sessions/*.json`, Terminal.app | sessions running right now and their tabs |
| the aeman board repository | your aeman tasks |
| the statusline input of Claude Code, Codex session logs, the Kimi coding API | usage limits |

Everything the panel adds itself (snoozes, hidden projects, focus, read marks, paired phones) lives in `~/.claude-dashboard/state.json`.

## Settings

| Variable | Default |
| --- | --- |
| `CLAUDE_DASH_PORT` | `7733` |
| `CLAUDE_DASH_MEMORY` | `~/.claude/projects/<home>/memory` |
| `CLAUDE_DASH_DATA` | `~/.claude-dashboard` |
| `CLAUDE_DASH_AEMAN_REPO` | `aenix-org/aeman-db`; an empty value turns the aeman tab off |
| `CLAUDE_DASH_AEMAN_USER` | `tym83` |
| `CLAUDE_DASH_GITHUB_OWNERS` | the author's users and orgs; comma-separated GitHub owners whose `owner/repo` mentions in memory count as repositories |
| `CLAUDE_DASH_PERSONAL_OWNERS` | the author's; owners whose every push and issue counts as your own work |
| `CLAUDE_DASH_KIMI_PODS` | none; Kimi accounts logged in inside Kubernetes pods, one per line: `label|kubeconfig|context|namespace|selector|kimi home|uid` |
| `CLAUDE_DASH_FINANCE_DB` | `~/.claude-dashboard/finance/finance.db` |
| `CLAUDE_DASH_FINANCE_MODEL` | the default Claude model; the model that answers finance questions |
| `CLAUDE_DASH_EDITOR_URL` | none; the http(s) address of a web text editor, opened inside the panel in the **Редактор** (editor) tab. Without it the tab is not shown; it is never shown on a phone |

Claude Code passes the rate limits only to the statusline, so the limits of Claude accounts need a statusline wrapper that saves them to `~/.claude-dashboard/limits/claude-<account>.json` and then runs your usual statusline.

## License

Apache License 2.0, see [LICENSE](LICENSE).
