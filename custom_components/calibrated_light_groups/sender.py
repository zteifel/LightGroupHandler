"""Deliver commands to physical lights without one slow light delaying the rest.

Every light is sent one command at a time, independently of the other lights.
While a light is busy only the newest command for it is kept: an older one
that has not been sent yet is dropped, so a light never works through a
backlog of outdated values.
"""
import asyncio
import logging

_LOGGER = logging.getLogger(__name__)

WAIT_LIMIT = 0.5   # Seconds a group command waits for its lights before returning.
CALL_LIMIT = 30.0  # Seconds before a command that never returns is given up.
REPLACED = "Replaced by a newer command"
PENDING = "Waiting for the light"


class Command:
    def __init__(self, service, data, context, status, fallback):
        self.service = service
        self.data = data
        self.context = context
        self.status = status
        self.fallback = fallback
        # Resolves to (status text, error text or None). Never raises.
        self.done = asyncio.get_running_loop().create_future()

    def finish(self, status, error=None):
        if not self.done.done():
            self.done.set_result((status, error))


class Sender:
    def __init__(self, hass, on_idle=None):
        self.hass = hass
        self.on_idle = on_idle
        self.waiting = {}  # entity ID -> newest command not yet started
        self.sending = {}  # entity ID -> command being sent
        self.tasks = {}

    def submit(self, entity_id, service, data=None, *, context=None, status="Sent", fallback=None):
        """Queue a light service call; return a future for its outcome.

        fallback is the service data to retry with if the first call fails.
        """
        old = self.waiting.get(entity_id)
        if old:
            old.finish(REPLACED)
        command = self.waiting[entity_id] = Command(service, data or {}, context, status, fallback)
        if entity_id not in self.tasks:
            self.tasks[entity_id] = self.hass.async_create_task(
                self._run(entity_id), f"calibrated light command {entity_id}", eager_start=False)
        return command.done

    def intent(self, entity_id):
        """True/False if the light is being switched on/off, None when idle."""
        command = self.waiting.get(entity_id) or self.sending.get(entity_id)
        return None if command is None else command.service == "turn_on"

    def busy(self, entity_id):
        return entity_id in self.tasks

    async def drain(self, entity_ids):
        """Wait until nothing is on its way to these lights."""
        tasks = [self.tasks[m] for m in entity_ids if m in self.tasks]
        if tasks:
            await asyncio.wait(tasks, timeout=CALL_LIMIT)

    def close(self):
        for command in self.waiting.values():
            command.finish("Cancelled", "Integration unloaded")
        self.waiting.clear()

    async def _call(self, entity_id, command, data):
        await self.hass.services.async_call(
            "light", command.service, data, target={"entity_id": entity_id},
            blocking=True, context=command.context)

    async def _send(self, entity_id, command):
        try:
            await self._call(entity_id, command, command.data)
            return command.status
        except Exception as error:
            if command.fallback is None:
                raise
            # A rejected optional color command must not prevent dimming.
            await self._call(entity_id, command, command.fallback)
            _LOGGER.warning("Color command failed for %s: %s", entity_id, error)
            return "Brightness sent; color failed: " + str(error)

    async def _run(self, entity_id):
        try:
            while command := self.waiting.pop(entity_id, None):
                self.sending[entity_id] = command
                try:
                    async with asyncio.timeout(CALL_LIMIT):
                        status = await self._send(entity_id, command)
                except asyncio.CancelledError:
                    for dropped in (command, self.waiting.pop(entity_id, None)):
                        if dropped:
                            dropped.finish("Cancelled", "Cancelled")
                    raise
                except Exception as error:
                    text = "No answer from the light" if isinstance(error, TimeoutError) and not str(error) else str(error)
                    _LOGGER.warning("Light command failed for %s: %s", entity_id, text)
                    command.finish("Error: " + text, text)
                else:
                    command.finish(status)
                finally:
                    self.sending.pop(entity_id, None)
        finally:
            self.tasks.pop(entity_id, None)
            if self.on_idle:
                self.on_idle(entity_id)


class Batch:
    """The light commands of one group request, with their diagnostic rows."""

    def __init__(self, on_done=None, failure="Some light commands failed: "):
        self.items = []
        self.on_done = on_done
        self.failure = failure

    def add(self, entity_id, row, future):
        row["status"] = PENDING

        def settle(done):
            row["status"] = "Cancelled" if done.cancelled() else done.result()[0]
        future.add_done_callback(settle)
        self.items.append((entity_id, future))

    async def finish(self, limit=None):
        """Wait briefly for the lights; slow ones carry on in the background.

        Return how many commands went out without a known error and raise for
        failures seen in time. Later failures are only logged.
        """
        pending = [f for _, f in self.items if not f.done()]
        if pending:
            await asyncio.wait(pending, timeout=WAIT_LIMIT if limit is None else limit)
        errors = [f"{m}: {f.result()[1]}" for m, f in self.items
                  if f.done() and not f.cancelled() and f.result()[1]]
        if self.on_done:
            self.on_done()
        if errors:
            from homeassistant.exceptions import HomeAssistantError
            raise HomeAssistantError(self.failure + "; ".join(errors))
        return len(self.items) - len(errors)
