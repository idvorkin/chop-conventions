// A small window in the top right corner that closes by itself:
//   osascript -l JavaScript mac_overload_window.js <title> <text> <seconds>
// It never becomes the active app, so typing stays where it was, and it is silent.
// A Focus holds notifications back; it does not hold back a window.
ObjC.import("Cocoa");

function run([title, text, seconds]) {
  const app = $.NSApplication.sharedApplication;
  app.setActivationPolicy(1); // accessory: no Dock icon, no menu bar

  const width = 480;
  const label = (words, font, bottom) => {
    const view = $.NSTextField.wrappingLabelWithString($(words));
    // Room for lines of 400, not 448: macOS once made the window 433 wide.
    view.preferredMaxLayoutWidth = 400;
    view.autoresizingMask = 2; // as wide as the window
    view.font = font;
    const lines = view.fittingSize.height;
    view.frame = $.NSMakeRect(16, bottom, width - 32, lines);
    return { view, top: bottom + lines };
  };
  const body = label(text, $.NSFont.systemFontOfSize(13), 16);
  const heading = label(title, $.NSFont.boldSystemFontOfSize(13), body.top + 6);
  const height = heading.top + 6;

  const screen = $.NSScreen.mainScreen.visibleFrame;
  const titleBar = 28;
  const panel = $.NSPanel.alloc.initWithContentRectStyleMaskBackingDefer(
    $.NSMakeRect(
      screen.origin.x + screen.size.width - width - 16,
      screen.origin.y + screen.size.height - height - titleBar - 16,
      width,
      height,
    ),
    1 | 2 | 128, // titled, closable, non-activating
    2, // buffered
    false,
  );
  // macOS greys the title bar's words in a window that is not active, too dark to
  // read, so the title is a line of the window; the bar's own is for VoiceOver.
  panel.title = $(title);
  panel.titleVisibility = 1; // hidden
  panel.contentView.addSubview(heading.view);
  panel.contentView.addSubview(body.view);
  panel.level = 3; // floating
  panel.collectionBehavior = 1 | 256; // every Space, and beside a full-screen app
  panel.becomesKeyOnlyIfNeeded = true;
  // A panel hides while its app is not active, and this one never is.
  panel.hidesOnDeactivate = false;
  panel.releasedWhenClosed = false;
  panel.orderFrontRegardless;

  app.performSelectorWithObjectAfterDelay("terminate:", $(), Number(seconds));
  app.run;
}
