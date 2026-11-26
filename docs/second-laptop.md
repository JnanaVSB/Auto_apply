# Using the dashboard from a second laptop

The dashboard and all your data stay on your main laptop, the one that runs `python -m app.web`. Another laptop opens it
through your own private Tailscale network, the same way a phone does ([phone-setup.md](phone-setup.md)). Nothing is
copied to the other laptop, and nothing outside your Tailscale network can reach the dashboard.

## What you need
- **On the main laptop:** the phone setup done once, sections "Read this first" and 1, steps 1 to 8 of
  [phone-setup.md](phone-setup.md). After that, **Settings → Phone** shows your `https://` address, for example
  `https://laptop.tail0000.ts.net`. You don't need a phone for this.
- **On the other laptop:** only Tailscale and a web browser. Install Tailscale and sign in to the **same** Tailscale
  account. Don't install auto_apply or Python there. The browser plugin is optional: download it there from
  **Settings → Browser plugin** (or copy it by USB stick), as [submitting.md](submitting.md) says in "On a second
  computer".

## Open it
1. On the main laptop, start the dashboard as usual: `python -m app.web`.
2. On the other laptop, with Tailscale on, open the `https://` address from **Settings → Phone** in the browser.
3. Log in with your dashboard password. Bookmark the address.

The main laptop must stay **on, awake and running the dashboard** the whole time. If it is asleep, off, or the dashboard
isn't running, the other laptop shows a plain browser error or "502" and no page: wake the main laptop, start the
dashboard, and reload. Nothing is lost.

## What works there, and what doesn't
The dashboard treats the other laptop like a phone, with its limits, except that a wide screen shows **Open and
fill** and **Read the form**:
- **Works:** jobs, filters, Ready to Apply, the Tracker (a long lane shows 100 cards at a time), Add, E-mails to
  check, Settings, uploading your resume or a background picture, and Gmail's Sync and Disconnect.
- **Filling forms with the browser plugin works once the plugin is installed on the other laptop too:** see
  [submitting.md](submitting.md), "On a second computer". It says what then leaves the main laptop (the key, your
  answers and the resume PDF, only inside your Tailscale network over https). With the plugin, use **Open and
  fill**. Without it, fill the form on the main laptop. **Do this on a computer** shows only on a phone's narrow
  screen; a job already marked still shows **On the computer list** and **Take it off** here, and Ready to Apply still
  lists it under **To do on a computer**.
- **Only on the main laptop:**
  - **Connecting Gmail.** Google sends you back to the main laptop's own address.
  - **Export to a folder.** It writes files on the main laptop's disk, without encryption.
  - **Changing the phone address**, and the first-password page of a fresh install.

## Safety
- Same rules as the phone guide's section 3: never `tailscale funnel`, and nothing else in front of the dashboard.
  It is never opened to the internet.
- Keep your Tailscale network to your own devices. Every device in it can reach the login page.
- You're logged out after 30 minutes without use and after 12 hours at most. Five wrong passwords in a row lock
  login for 15 minutes everywhere: main laptop, other laptop and phone together.
- Use only a laptop that is yours. If other people use it too, press **Log out** when you're done, and don't let its
  browser save the password.
- **Lost or sold the other laptop:** first remove it in Tailscale's admin page (**Machines**). Then, on the main laptop,
  open **Settings → Phone** and press **Log out all devices**. It also removes every browser in **Settings → Browser
  plugin**, the lost laptop's too, so the main laptop's plugin needs a new key.

## Stop using it
Remove the other laptop from Tailscale's admin page. Nothing needs to change on the main laptop. To turn off remote
access completely, follow "Undoing it all" in [phone-setup.md](phone-setup.md).
