# Use a session and its board

1. [Start Foundry](../../README.md#start) and [register a project](../MULTI_PROJECT.md). For a first attempt, use a disposable repository with no confidential files.
2. Open **Sessions**, select the project, and choose **New session**. Select Claude Code or Codex and the model and mode available for that project. Follow [provider setup](../PROVIDER_INTEGRATION.md) if the CLI needs sign-in.
3. Send a prompt in the conversation panel. The panel shows provider messages, tool activity and permission prompts. Read the full request before approving an action. Claude plan approval appears in the conversation when Claude asks to exit planning.
4. Inspect outputs on the board. Pan or zoom the canvas, move or expand cards, add a note or drop a supported file onto the board. View PDF, `.docx`, source files, images and supported 3D models in their cards. Convert old `.doc` files to `.docx` before uploading.
5. Close a card to remove it from the board. To remove a card that is already hidden, open **Show hidden** and click the **×** beside it. Use **Undo** immediately or **Closed** to reopen it later. Use **History** for recorded board checkpoints and select an older session in the session list to inspect its transcript and outputs.

If one card covers a PDF, move the top card away to interact with the PDF. See [verification and open gaps](../IMPLEMENTATION.md) for tested behavior. Review branches and integration results under **Changes**.
