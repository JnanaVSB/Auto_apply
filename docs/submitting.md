# Filling job forms with the browser plugin

The plugin fills a job's form in your browser with the answers you saved in the dashboard. You check the form and press
Submit yourself: the app never sends an application for you.

## Quick start
This connects the plugin to your dashboard. Before your first fill, read
[Read this before your first fill](#read-this-before-your-first-fill). Menus in Chrome change, so a name may differ a
little.

The setup page has three steps: **1. Get the plugin**, **2. Load it in Chrome**, **3. Connect**.

### 1. Get the plugin
1. In Chrome, press your picture at the top right, then **Add**, to make a profile (a separate Chrome with its own
   plugins). Use it for nothing else: another plugin there could read what gets filled in. *Good:* a second window
   opens. This is **the plugin's window**. If Chrome asks you to sign in to a Google account: not needed, carry on
   without one.
2. Your usual window stays as it is. In the plugin's window, open the dashboard (on the main laptop it is at
   `http://127.0.0.1:8765`, started with `python -m app.web`) and log in once more there. Do all the steps there, and
   press **Open and fill** there too. *Good:* your dashboard, in the plugin's window.
3. Press the gear at the left, then the **Integrations** tab, then **Browser plugin**. *Good:* you see **Get the
   plugin**. If you see a list of browsers instead, press **Add another browser**.
4. Press **Download the plugin**. *Good:* a zip file (a packed folder) is in **Downloads**.
5. Right-click it, then something like **Extract** (or double-click it). *Good:* a folder named `auto-apply-plugin`
   (on some computers it sits inside a folder named after the zip).
6. Drag the folder `auto-apply-plugin` to your home folder, the one with your name, and keep it there for good. If it
   moves later, the plugin has to be connected again. *Good:* the folder is there.
7. Press **Next**. *Good:* you see **Load it in Chrome**.

### 2. Load it in Chrome
1. Press **Copy** next to `chrome://extensions`, paste it into a new tab of the plugin's window and press Enter.
   *Good:* Chrome's list of plugins (it calls them extensions).
2. Turn on **Developer mode**, at the top right. *Good:* a **Load unpacked** button appears.
3. Press **Load unpacked**, click the folder `auto-apply-plugin` once and press **Select** (**Open** on some
   computers); don't go inside it. *Good:* **Auto Apply** is in the list, and its **Connect** page opens by itself.
4. Back on the dashboard, press **I can see it in the list**. *Good:* you see **Connect**.

### 3. Connect
1. A name is filled in; change it if you like. Press **Make my connect code**. *Good:* a code shows as dots.
2. Press **Copy**: it works while the dots hide the code. *Good:* the page says it was copied. If you close or reload
   the page before pasting, make a new code.
3. On the plugin's **Connect** page, paste the code into the box. *Good:* dots in the box.
4. Press **Connect**. *Good:* a few seconds later the plugin says it is connected, and on the dashboard "Waiting for the
   plugin…" turns into "Connected" by itself. Still waiting after a minute? Look at what the plugin's page says.

If the plugin's Connect page isn't open, right-click the plugin's icon in Chrome, then **Options**. The icon may be
under the puzzle piece, Chrome's list of plugins at the top right.

### On another computer
The dashboard and your data stay on the main laptop. This needs Tailscale (your own private network between your
devices): set it up on the main laptop with the [phone guide](phone-setup.md) and on the other computer with
[second-laptop.md](second-laptop.md). Then, on that other computer:
1. Make a Chrome profile for the plugin alone, as above. *Good:* a second window, the plugin's window.
2. In it, open the address that **Settings → Phone** shows on the main laptop (it looks like
   `https://laptop.tail0000.ts.net`) and log in. *Good:* your dashboard.
3. Follow the same three steps there. The code you make this way holds the address and the key. *Good:* when you press
   **Connect**, Chrome asks something like whether the plugin may reach one address. Allow it only if it is the one in
   **Settings → Phone** on the main laptop.

### Update the plugin
**Settings → Browser plugin** says "An update is available" next to a browser whose plugin is old. Do these on the
computer where that browser is:
1. Press **Update** next to it. *Good:* the update steps show.
2. Press **Download the plugin** and unzip it. *Good:* a folder named `auto-apply-plugin`.
3. Replace the old folder with the new one: same place, same name. Do not put one inside the other. *Good:* still one
   `auto-apply-plugin` folder there.
4. Open `chrome://extensions` in the plugin's window and press **Reload**, the round arrow on **Auto Apply**. The
   dashboard must be running when you press it. *Good:* it shows the new version, the browser stays connected, and the
   dashboard turns to "up to date" by itself. If that line doesn't change, press **Reload** once more.

## Read this before your first fill
1. **A site's own script sees what is filled.** The moment a box is filled, the site's own script can see it, send it
   and even press its own Submit. The plugin can't stop that. Fill only jobs you would apply to.
2. **Every employer on a site shares one website.** All the employers on Lever share one website, and so do those on
   Greenhouse and on Ashby. Before a fill, close other tabs on that same site. Read the job's name in the plugin's popup
   before you press Fill. If Open and fill leaves your tab empty while the job's box says your answers went to the
   browser, something else took the fill: stop, and look at Settings → Browser plugin.
3. **Load a copy of the plugin, not the project's own folder.** "Install" below says why.
4. **Use a Chrome profile that holds only this plugin.** Any other plugin allowed on job sites can read what is filled.
5. **The key sits unencrypted in your Chrome profile.** A program running as you, or a backup of that folder, can read
   it. It needs a live login to get anything, and pressing Remove in Settings → Browser plugin kills it at once.
6. **Fixes don't arrive by themselves.** A fix to the plugin means replacing your copy and pressing Reload. Keep Chrome
   itself updated too.

## What the app never does
- It never presses Submit, and it never sends an application.
- Nothing fills without your yes for this job: Open and fill in the job's box, or Fill in the plugin's popup.
- It draws no button inside a job's page.
- **Open the posting** only opens the posting. It never fills.
- While it watches the form, it never reads a password box, or a box whose question mentions a password, passcode or
  PIN.
- Passwords, bot checks and the lines under **Left for you** stay yours.

## Install
The steps are in the [Quick start](#quick-start). This part says why, and what to check.

**A profile for the plugin alone.** Another plugin there could read what gets filled in. Other plugins must not be able
to reach `127.0.0.1` (this computer's own address) or your phone's address. If you use a profile with other plugins
anyway, set each one's site access by hand.

**A folder outside the project.** The zip holds only the plugin's program: no key, no answers, no data. Or, instead of
downloading it, in a terminal, in the project's folder, run:

```bash
mkdir -p "$HOME/auto-apply-plugin" && cp -r plugin/. "$HOME/auto-apply-plugin/"
```

Copy from a version that you, or someone you trust, have read. Chrome runs the files in the folder you give it, and a
change on disk reaches the plugin with no reload. So a folder you work in would be live code.

Keep the folder's path for good. Chrome names the plugin by its folder, and your key is tied to that name. If the folder
moves, the plugin gets a new name and its key is refused: connect it again with a new code.

**The connect code** is what you paste to connect a browser. It holds that browser's key: a long secret the plugin shows
your dashboard. Made on the main laptop, the code is the key alone. Made through the address in Settings → Phone, it is
that address, a `#`, then the key.
- It is shown once. If you lose it, make a new one.
- Give it to nobody, and use only a code you made yourself, in your own dashboard.
- Each browser gets its own code, so you can remove one without touching the others. A new code adds a new entry. One
  you leave unused stays in the list as "Not connected yet": remove it there.
- Copying it leaves it in your clipboard.
- **If you pasted it into an address bar by mistake,** remove that browser in the list and make a new code. A code with
  an address opens your own dashboard, and the part after `#` is not sent there, but it stays in the browser's history
  (which may be synced, or shared for search suggestions). A key alone goes to the search engine.

**To connect a plugin that is already connected,** right-click its icon and choose **Options**: the Connect page opens.

**A plugin connected to another computer sends nothing when you paste a code without an address.** It says so: such a
code is for the dashboard on this computer. To stay with the other computer, make the code in its dashboard, opened here
at the address in its Settings → Phone. To switch to this computer, press **Connect** a second time.

**Check what connected.** In **Settings → Browser plugin**, open **Added dates and plugin IDs**. Each browser's Plugin ID
must match the ID on `chrome://extensions`. If it doesn't, remove that browser. Then close Chrome and open it again,
once: the plugin should still be connected.

## On a second computer
The plugin can also fill forms on another computer of yours, for example a Mac, while the dashboard and all your data
stay on the main laptop. The other computer reaches the dashboard through its private Tailscale address, as in
[second-laptop.md](second-laptop.md). Set that up first: the phone setup on the main laptop, then Tailscale and the
login on the other computer. Then follow "On another computer" in the [Quick start](#on-another-computer).

This has not been tried on macOS in this project: if a step differs there, follow Chrome's own words. On macOS, not
tried here: the zip lands in **Downloads**, Safari may unzip it by itself, a double-click in Finder unzips it otherwise,
and Chrome's own menus sit in the menu bar at the top of the screen. Instead of downloading there, you can copy the
`plugin` folder from the project on the main laptop with a USB stick.

**What leaves the main laptop:** the plugin's key, and during a fill the answers it fills (your name, e-mail, phone and
the rest you saved) and the resume PDF. They travel only inside your own Tailscale network, over https, and never over
the open internet, as long as the address is your own. Anyone you let into your Tailscale network can reach that
address too. The other computer's Chrome profile keeps the key unencrypted, as on the main laptop.

**The plugin's version** there must be **0.5.0** or later, to read a code that holds an address. (A copy older than
0.3.0 sends the key without asking the address to prove itself, and one older than 0.2.0 can only reach a dashboard on
its own computer.)

**Check that it reached your dashboard.** On the main laptop's **Settings → Browser plugin**, this browser must show as
connected today, with a **Plugin ID** equal to the one on the other computer's `chrome://extensions`. If it shows "Not
connected yet", Connect didn't finish, or the plugin is talking to something else: see "If you used a wrong address"
below. Connect has already refused any address that couldn't prove it is your dashboard; this check shows that the right
browser arrived.

**The address in the code is your own.** It comes from your dashboard's Settings → Phone. The plugin refuses anything
but an `https://….ts.net` address, and before the key leaves it asks that address to prove it is the dashboard that made
the code, at that very address. Someone else's address can't prove that about your code, so the key isn't sent and
nothing is kept ("didn't prove it is the dashboard"). The plugin names the address as it connects, and so does Chrome's
question (Chrome asks nothing if you already allowed that address). A code without an address needs no proof: whatever
answers on this computer's port 8765 gets the key.

What the proof does **not** stop:
- **a code given to you by someone else:** their address can prove it holds their own key. Use only a code from your
  own Settings → Browser plugin.
- someone inside your Tailscale network who already has the key: keep the network to your own devices.
- a proved address that later changes hands (a Tailscale name given to another machine): the proof is made once, at
  Connect.
- plugins older than 0.3.0: they send the key at Connect without asking for a proof, so update them.
- **a second computer connected with an older plugin:** updating doesn't make that pairing safe. After the update the
  plugin asks the kept place for the proof, without the key and with no press, but a wrong place that took the key back
  then holds it and passes. The sure way is a new code: on that computer, open your dashboard at the address in
  Settings → Phone, add the browser again, connect with the new code, check it arrived (above), then remove the old
  entry. A place that can't prove itself gets nothing until it does or you connect again.
- someone who has a copy of your dashboard's data and its password: with it they can make the proof for every browser
  paired there.

A wrong place that did get the key becomes the plugin's dashboard: it sees the address of every job form you open in
that profile and what you type into those forms, and it can fill them, until the plugin is connected again with a new
code. Removing the browser on your dashboard does **not** stop that.

**If you used a wrong address** (someone else's code): the plugin doesn't give the key back, so connecting again needs a
new code.
1. **To stop it at once,** remove the plugin from Chrome on the other computer (`chrome://extensions`, **Remove**).
   Load it again and connect it as in the Quick start.
2. **Or, keeping the plugin:** on the other computer, open your own dashboard at the address in Settings → Phone, add
   this browser again in **Settings → Browser plugin**, connect with the new code, and check it arrived (above).
3. **Then** remove the **old** entry for that browser in Settings → Browser plugin: the key the wrong place got stops
   working at once.

**While you use it:**
- The main laptop must be on, awake and running the dashboard, and Tailscale must be on on both computers. Otherwise the
  plugin says it can't reach the dashboard; nothing is lost.
- **Open and fill** and **Read the form** show on the other computer's screen as on the main laptop. On a phone's
  screen they stay hidden and the job's box says filling happens on a computer.
- You still check every form and press Submit yourself: nothing is ever submitted by itself.
- **Log out all devices** (Settings → Phone) removes every browser, the other computer's too; each then needs a new
  connect code.

## Each job
The plugin works in Chrome only: with the dashboard on this computer's port 8765, or on another computer of yours
through its Tailscale address ("On a second computer").

**Open and fill** is in the job's box, under **Fill the form**. It shows once every decision is answered and a browser
is connected. It opens the form in a new tab and fills it. Reload this page to see how it went: the box doesn't update
by itself. Words you may see in its place:
- **Answer the decisions above first:** some questions are still open.
- **Connect a browser first:** follow the [Quick start](#quick-start).
- **Today's limit of different jobs is reached:** a job already filled today can still be filled again. Others wait
  for tomorrow, or raise or switch off the limit.
- **This job's fill can start in a few minutes:** that's the pause between different jobs.

Both numbers are in **Settings → Filling forms**. The limit is 10 different jobs a day (0 = no limit) and the pause is 2
minutes, unless you change them. **A job you already filled today can be filled again as often as you like:** it
doesn't count toward the limit and doesn't wait, from the button and from the toolbar alike. "Filled today" means any
press on it today, even one no browser took. Each fill still has its own line under Recent fills. Filling a job again
ends that job's fill if one is still running, and the pause before another job counts from the newest fill, repeats
included.

If a press is refused, the form's tab may still open; the plugin's popup then says no fill was waiting, and the job's
page in the dashboard says why.

**The toolbar's Fill** does the same for the form in the tab you are looking at. Press the plugin's icon, read the job's
name, and press **Fill**. You must be logged in to the dashboard. Toolbar fills show on the dashboard's first page for 7
days, so you can spot one you didn't start. If the toolbar starts fills of many different jobs in a day (half the day's
limit, or 5 with no limit) or 30 toolbar fills of any jobs, every page shows a warning that the browser's key may not
be only yours. It stops nothing: if you didn't press them all, remove that browser in Settings → Browser plugin and
make a new code.

Stay on the form's tab while it fills. In a tab behind, a drop-down the plugin left can stay open over the next
question.

**What is left for you:**
- **Left for you** in the job's box lists what you do yourself on the form. The app never answers these.
- **Check these on the form** appears after a fill. It lists what the plugin couldn't set, and what looks different from
  what the app read. On Greenhouse the plugin picks in a drop-down only when exactly one choice has the answer's whole
  words. On other sites, and for a question that starts with a country, place or state, a custom drop-down is yours to
  pick. A searchable drop-down left for you may still have been sent your answer: the plugin types it in to find the
  choice, so the site may have seen your answer typed in.

**When a fill stops,** the box and the popup say why:
- **The site wants to check you are a person:** finish the check in the tab, then fill in the rest yourself.
- **The site says you've reached its limit:** try this job again later.
- **The page didn't look like this job's form:** check the tab, then press Open and fill again.
- **The form wouldn't let the plugin set any box:** fill it in yourself.
- **This tab was reloaded,** which only the popup says: a reload doesn't fill again, and the form may be empty. Press
  Fill to start over.

**Ashby forms** have to be read first. Press **Read the form** in the job's box. A new tab opens, the plugin reads the
questions, and nothing of yours goes to the site. This doesn't count as a fill. Then reload the job's page, answer what
is open, and use Open and fill. The plugin can't read yes/no buttons, or questions that appear after an answer: do
those yourself on the form.

These questions are what the page showed, and a script on the page can change them: read them before you fill. So apart
from your name, e-mail and resume, under their plain words, each answer waits for you to press Use, or Use all. Use
works for a file too, such as a cover letter: if a newer version is made, you say yes again. If a later read finds fewer
questions, the box says how many went. If it finds under half of them, the saved form stays, and the popup says so.

## After you press Submit
- **It looks sent. If the site took it, press I submitted it.** The plugin noticed a press of one of the form's own
  submit buttons. Any of them counts, even one with other words, such as Save draft. Nothing is recorded yet, because
  the site may have refused the form.
- **Some sites' Submit buttons aren't noticed.** On Ashby nothing is noticed yet: it has no form to go by, until a real
  application there has shown which button is its Submit. **I submitted it** works all the same.
- **The popup** says only that you pressed Submit, as it can't see the job's box.
- **I submitted it** saves the record and moves the card to Applied. You choose the date.
- **I didn't send it** ends the fill and wipes what the plugin read. Nothing is recorded and no card moves. It still
  counts towards the day's fills, because your answers did go to the page.
- **Closing the tab** records nothing. You can still say what happened afterwards, in the job's box.
- **This application looks sent.** After your press of Submit, the form's tab moved on to another page of the same
  site within 2 minutes, while you were logged in to the dashboard (plugin 0.4.1 or later). Open and fill and the
  toolbar's Fill then wait for you, so the job isn't filled again by mistake. **I submitted it** records it as above;
  **I didn't send it** takes the mark away, and the job can be filled again at once. Nothing is recorded by itself:
  the site may have shown an error page, or the page may have moved on for another reason. A reload of the form's own
  page doesn't count (also with a / added, in capitals or with %XX for a letter), and neither does a page on another
  site. On Ashby a press isn't noticed, so a job there never looks sent by itself.
- **If the form reloads or changes its address before the site's own answer, nothing is marked:** the fill ends there,
  so press **I submitted it** yourself if the site took it.
- **What is kept of that page:** its site and path only, never the part after ? or # and nothing on the page. A part
  of the path is kept only if it is a short plain word: small letters a to z, - and \_, at most 24 of them, such as
  thanks, thank-you, confirmation or job_app. Every other part is kept as \*: anything with a digit, a capital, a dot,
  an @ or another sign, so an application's number, an e-mail or a token stays out. A name written as small letters
  and -, such as jane-doe, is a plain word and stays. The job's box shows it. It stays with that fill in your encrypted
  database, like the rest of the fill's line, also after **I didn't send it**.
- **You applied to a job like this.** A job's page says so when another job has the same company, title and places
  (a repost, or the same job on another board) and you recorded it, or it looks sent ("You may have applied"), with
  that day and a link to it. A job with no company or no title never matches. It is only a warning: it stops nothing.

**Recording by itself** is off for every site. A site can be switched on only after a first real application there has
shown what its thank-you page looks like. Once on, the app records by itself if that page follows your own press of
Submit within 2 minutes, while you are logged in.

Be careful with this one. A wrong automatic record can't be erased: you can only mark it by moving the card back. A
page can fake a thank-you page after your real press, and a page can also make a click of yours count as that press. So
read the form and the site's own answer before you press **I submitted it**.

## What the record means
- **What the form held when last checked** is what the form showed the plugin. It isn't proof of what the site received.
- The plugin reads the form every 5 seconds or so, so a change in the last few seconds may be missed.
- Only questions the app knew about are there. A new question you answered on the form isn't.
- The record names the PDF the app handed out. It says the box showed another file only if its name differs. That other
  name is never kept, as it may hold a person's name.
- With no read to go on, the record is by hand: **What the app prepared (you applied by hand)**.

## One thing nobody can prevent
A page's own script can act on a change, and that includes ticking a radio button or a box. Any script on one of these
sites can reach every form on that site. What the plugin reads back comes through the page, so a page can show it
something false.

## Other things to know
- After a Submit, filled values go into Chrome's form history, the same as typing by hand.
- Whatever answers on port 8765 gets the key. So a program that takes that port while the dashboard is off would hear
  it. That needs a program already on your laptop, and such a program can usually read the key anyway.
- On a second computer, the key goes to the address in your connect code, and only there. If it was wrong, see "If you
  used a wrong address".
- Someone with the key and a live login could reach the answers of up to the day's limit of different jobs each day,
  until you press Remove; with the limit switched off (0), of any number of jobs.

**If something looks wrong,** go to Settings → Browser plugin and press **Remove** on that browser. If you aren't sure
which one, remove them all. If your phone is set up, **Log out all devices** in Settings → Phone does that too, and each
browser then needs a new connect code.
