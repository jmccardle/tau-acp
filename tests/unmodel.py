"""A τ extension for the tests: the command ``/unmodel`` writes a ``Config`` that clears the model
(``{"model": null}``, τ 0.19) on the cursor's line, as τ's router does when ``once`` puts a line
that had no model back on none. Loaded with ``-e`` through tau-acp's serve arguments."""

from tau import Body, Config, Cursor


class Unmodel:
    name = "acpunmodel"

    def __init__(self):
        self.commands = (self.unmodel,)

    async def unmodel(self, cursor: Cursor):
        """Clear the model from here down."""
        cursor.write(Body.Config(Config('{"model":null}')))


extensions = [Unmodel()]
