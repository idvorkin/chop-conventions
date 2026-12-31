# Asks to Infinitary

_Loaded on demand: setting up, checking and removing the way from a call to Infinitary._

Infinitary's Inbox takes notes only on the computer where Infinitary lives. So a small program on a Mac that can reach it,
the receiver, takes asks from the Mac with the calls and drops each one in the Inbox:

`infinitary_send.py` (Mac with the calls) → Tailscale → `infinitary_call_receiver.py` (the other Mac) → `infinitary-axi note`

The sender signs each ask with a key made only for this. Its private half never leaves the Mac with the calls; the
receiver has only the public half, and `ssh-keygen`, which comes with macOS, signs and checks. No SSH connection is made.

The receiver listens only on its Mac's Tailscale address, under the user's own account. It takes one thing: a text of up
to 8,000 characters with its id, signed by that key and sent from the one Mac its settings name. Everything else gets
`failed`: another key, another device, another kind of request, or more than ten requests in a minute. The key can't read
anything or run another command. The same text has the same id, and Infinitary records an id once.

## Set up

Both Macs need this skill, `uv` and Tailscale. The other Mac also needs the `background-item` skill beside this
one, and what that asks for. The names, port and key below are made up; the real ones go only in
`~/.config/call-larry/infinitary.toml` on each Mac.

**1. The Mac with the calls.** Make the key, and write the settings:

```bash
mkdir -p -m 700 ~/.config/call-larry
ssh-keygen -q -t ed25519 -N '' -C call-larry -f ~/.config/call-larry/infinitary_key
```

```toml
[send]
host = "home-mac.example.ts.net"
port = 47800
```

**2. The other Mac.** Write its settings, with the line in `infinitary_key.pub` as the public key:

```toml
[receive]
port = 47800
only_from = "travel-mac.example.ts.net"  # the full name `tailscale whois` gives for the Mac with the calls
public_key = "ssh-ed25519 AAAA..."
note_command = ["orb", "-m", "my-machine", "infinitary-axi", "note"]
```

`note_command` is for an Infinitary that lives in an OrbStack machine. For one on this Mac, use the full path that
Infinitary's Settings, Integrations shows, and `"note"`. The Infinitary command must be switched on there. Then:

```bash
~/.claude/skills/call-larry/infinitary_call_receiver.py install
```

It starts now and at each login, with no administrator rights, and macOS shows it as Infinitary Call Receiver.
Run `install` again after its settings or the skill change.

**3. Try it** from the Mac with the calls, not during a call or a recording:

```bash
echo "This is a test of the way from a call to Infinitary. Nothing to do." | ~/.claude/skills/call-larry/infinitary_send.py
```

`~/Library/Logs/infinitary-call-receiver.log` on the other Mac has one line for each request: the time and what came of
it, never the text.

## Switch it off, or remove it

On the Mac with the receiver:

```bash
~/.claude/skills/call-larry/infinitary_call_receiver.py uninstall
```

That stops it and takes it out of login; `install` brings it back. To remove it for good, also delete
`~/.config/call-larry/infinitary.toml` on both Macs, and `infinitary_key` and `infinitary_key.pub` beside it on the Mac
with the calls.
