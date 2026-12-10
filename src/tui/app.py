"""Stigmergy TUI shell — the terminal layer, separated from the agent logic.

Terminal I/O only: widgets, output helpers and input dispatch. The application
(the graph wiring in main.py) subclasses TUIApp, supplies its own message
handler, and renders results through write_agent / write_error.
"""

from typing import Awaitable, Callable, Optional, Sequence

from rich.markup import escape
from textual.app import App, ComposeResult
from textual.containers import Vertical
from textual.widgets import Footer, Header, Input, RichLog, Static

# User message handler: receives text, returns a coroutine.
MessageHandler = Callable[[str], Awaitable[None]]

DEFAULT_PLACEHOLDER = (
    "Hi! Describe a task — I'll plan it, build a task graph, run it and review "
    "the result."
)


class TUIApp(App):
    """Chat interface: accepts user text, prints answers and status."""

    CSS = """
    RichLog {
        border: solid $accent;
        padding: 0 1;
    }
    #composer {
        dock: bottom;
        height: auto;
    }
    #status {
        height: 1;
        padding: 0 1;
        color: $text-muted;
        background: $surface;
    }
    """

    def __init__(
        self, on_message: Optional[MessageHandler] = None, startup_lines: Sequence[str] = ()
    ) -> None:
        """Build the shell.

        Args:
            on_message: The application's text handler, awaited on every submit.
            startup_lines: Lines written into the chat when the app mounts, before
                the hint. The application supplies what it wants the user to know
                at startup (the CLI puts the working folder here).
        """
        super().__init__()
        # Callback implemented by the application (agent logic lives elsewhere).
        self.on_message = on_message
        self.startup_lines = startup_lines

    def compose(self) -> ComposeResult:
        """Create child widgets for the app."""
        yield Header()
        yield RichLog(id="chat", wrap=True, markup=True)
        with Vertical(id="composer"):
            yield Static("", id="status")
            yield Input(id="prompt", placeholder=DEFAULT_PLACEHOLDER)
        yield Footer()

    def on_mount(self) -> None:
        for line in self.startup_lines:
            self.write_system(line)
        self.write_system("Describe a task and press Enter.")
        self.query_one("#prompt", Input).focus()

    # ----- terminal output -----

    def write_user(self, text: str) -> None:
        self._log(f"[bold cyan]You:[/bold cyan] {escape(text)}")

    def write_agent(self, text: str) -> None:
        self._log(f"[bold yellow]Agent:[/bold yellow] {escape(text)}")

    def write_agent_continuation(self, text: str) -> None:
        """Indented continuation line of an agent message (no label)."""
        self._log(f"       {escape(text)}")

    def write_prompt(self, text: str) -> None:
        """A question the agent needs answered before it can continue."""
        self._log(f"[bold magenta]Question:[/bold magenta] {escape(text)}")

    def write_error(self, text: str) -> None:
        self._log(f"[bold red]Error:[/bold red] {escape(text)}")

    def write_system(self, text: str) -> None:
        self._log(f"[dim]{escape(text)}[/dim]")

    def _log(self, markup: str) -> None:
        log = self.query_one("#chat", RichLog)
        log.write(markup)
        log.scroll_end(animate=False)

    # ----- status / input state -----

    def set_status(self, text: str) -> None:
        """Show a one-line state indicator above the prompt."""
        self.query_one("#status", Static).update(f"[dim]{escape(text)}[/dim]")

    def set_input_enabled(self, enabled: bool, placeholder: Optional[str] = None) -> None:
        """Enable or disable the prompt, optionally changing its placeholder."""
        prompt = self.query_one("#prompt", Input)
        prompt.disabled = not enabled
        prompt.placeholder = placeholder or DEFAULT_PLACEHOLDER
        if enabled:
            prompt.focus()

    # ----- terminal input -----

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        text = event.value.strip()
        if not text:
            return

        event.input.value = ""
        self.write_user(text)

        if self.on_message is not None:
            await self.on_message(text)


if __name__ == "__main__":
    # Run without an agent — empty UI only (for checking the interface).
    TUIApp().run()
