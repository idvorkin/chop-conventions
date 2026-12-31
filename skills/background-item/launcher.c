// The program inside a background item's app: it becomes the command it is given.
// macOS names a background item after the first program in its plist, so this one carries the item's name.
// exec keeps the process, so launchd's restarts and signals reach the command as if it had been started directly.
#include <stdio.h>
#include <unistd.h>

int main(int argc, char *argv[]) {
    if (argc < 2) {
        fprintf(stderr, "usage: %s <command> [arguments]\n", argv[0]);
        return 64;
    }
    execvp(argv[1], argv + 1);
    perror(argv[1]);
    return 127;
}
