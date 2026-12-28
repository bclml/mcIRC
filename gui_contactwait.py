"""Gives the radio enough time to hand over its whole contact list.

The meshcore library waits 5 seconds for the complete list, then carries on as if the radio had no contacts at all.  A full radio (350
contacts) needs 6 to 7 seconds over Wi-Fi, so most reads came back empty: favorites were dropped, the 'on radio' count was off, and a
message to someone the full radio had lost couldn't make room for them.
Importing this module makes every contact read wait up to WAIT seconds (it still returns the moment the list is complete), and a list
that doesn't arrive is marked with INCOMPLETE in the output - so nobody takes it for an empty radio again."""
WAIT = 20                                       # seconds; below the 30 s mcIRC gives an ordinary command
INCOMPLETE = "CONTACT_LIST_INCOMPLETE"

try:
    from meshcore import EventType, logger
    from meshcore.commands.contact import ContactCommands
except ImportError:                             # (no meshcore library, or one laid out differently: its own behaviour stays)
    ContactCommands = None

if ContactCommands is not None:
    _original = getattr(ContactCommands, "_mcirc_original_get_contacts", ContactCommands.get_contacts)      # the real one, even if this is loaded twice
    ContactCommands._mcirc_original_get_contacts = _original

    async def get_contacts(self, lastmod=0, timeout=5):
        ev = await self._mcirc_original_get_contacts(lastmod=lastmod, timeout=max(timeout, WAIT))
        if ev is None or ev.type == EventType.ERROR:
            logger.warning(f"{INCOMPLETE}: {getattr(ev, 'payload', None)}")
        return ev

    ContactCommands.get_contacts = get_contacts
