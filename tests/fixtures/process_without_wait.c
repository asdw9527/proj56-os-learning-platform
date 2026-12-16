#include <stdio.h>
#include <unistd.h>

int main(void) {
    int ready[2];
    if (pipe(ready) != 0) return 1;

    pid_t child = fork();
    if (child < 0) return 1;
    if (child == 0) {
        close(ready[0]);
        puts("CHILD_DONE");
        if (fflush(stdout) != 0 || write(ready[1], "x", 1) != 1) return 1;
        close(ready[1]);
        return 0;
    }

    close(ready[1]);
    char signal;
    if (read(ready[0], &signal, 1) != 1) return 1;
    close(ready[0]);
    /* The pipe orders the output. The parent deliberately never reaps its child. */
    puts("PARENT_DONE");
    return 0;
}
