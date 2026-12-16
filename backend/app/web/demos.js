export const processDemos = {
  reaped: `#include <stdio.h>
#include <sys/wait.h>
#include <unistd.h>

int main(void) {
    pid_t child = fork();
    if (child < 0) return 1;
    if (child == 0) {
        puts("CHILD_DONE");
        return 0;
    }
    int status;
    if (waitpid(child, &status, 0) != child || !WIFEXITED(status)) return 1;
    puts("PARENT_DONE");
    return 0;
}
`,
  unreaped: `#include <stdio.h>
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
    char ready_signal;
    if (read(ready[0], &ready_signal, 1) != 1) return 1;
    close(ready[0]);
    puts("PARENT_DONE");
    return 0;
}
`
};
