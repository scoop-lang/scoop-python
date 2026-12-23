// Project the platform-owned descriptors without depending on C struct offsets
// in the generated Scoop or Python code. No ownership crosses this boundary.
#define _GNU_SOURCE 1
#include <errno.h>
#include <scoop/platform/pty.h>
#include <scoop/platform/tty/terminal.h>
#include <stddef.h>

typedef struct {
  scoop_terminal *owner;
  int32_t fd, resize, error;
} ScoopyTerminal;

ScoopyTerminal scoopy_open_terminal(void) {
  scoop_terminal *t = scoop_terminal_open();
  if (!t)
    return (ScoopyTerminal){NULL, -1, -1, errno};
  return (ScoopyTerminal){t, t->fd, t->notify_read, 0};
}

int32_t scoopy_drain_resize(scoop_terminal *terminal) {
  return scoop_terminal_watch_drain(terminal) < 0 ? errno : 0;
}

int32_t scoopy_pty_fd(ScoopPlatformPty *pty) {
  return scoop_file_handle(pty->output);
}

int32_t scoopy_pty_pid(ScoopPlatformPty *pty) {
  return (int32_t)pty->process.value;
}

ScoopPlatformProcessWait scoopy_try_wait(ScoopPlatformPty *pty) {
  return scoop_platform_pty_try_wait(pty);
}

typedef struct {
  int64_t columns, rows, width, height;
  int32_t error;
} ScoopyDimensions;

ScoopyDimensions scoopy_terminal_size(scoop_terminal *terminal) {
  scoop_terminal_size size = scoop_terminal_get_size(terminal);
  return (ScoopyDimensions){size.columns, size.rows, size.width_pixels,
                            size.height_pixels, size.columns < 0 ? errno : 0};
}

int32_t scoopy_terminal_close(scoop_terminal *terminal) {
  return scoop_terminal_close(terminal) < 0 ? errno : 0;
}

int32_t scoopy_terminal_raw(scoop_terminal *terminal, bool enable) {
  return scoop_terminal_set_raw(terminal, enable) < 0 ? errno : 0;
}
