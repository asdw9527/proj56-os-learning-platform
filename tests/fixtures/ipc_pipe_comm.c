#include <errno.h>
#include <stdio.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

static int receive(int read_end) {
    char recovered[128];
    size_t length = 0;
    for (;;) {
        ssize_t count = read(read_end, recovered + length, sizeof recovered - length);
        if (count < 0 && errno == EINTR)
            continue;
        if (count < 0)
            return 1;
        if (count == 0)
            break;
        length += (size_t)count;
        if (length == sizeof recovered)
            return 1;
    }
    if (close(read_end) != 0)
        return 1;
    printf("RECV=%.*s\n", (int)length, recovered);
    return fflush(stdout) != 0;
}

int main(void) {
    char line[128];
    if (!fgets(line, sizeof line, stdin))
        return 1;
    const size_t length = strcspn(line, "\n");
    int ends[2];
    if (pipe(ends) != 0)
        return 1;
    pid_t child = fork();
    if (child < 0)
        return 1;
    if (child == 0) {
        if (close(ends[1]) != 0)
            return 1;
        return receive(ends[0]);
    }
    if (close(ends[0]) != 0)
        return 1;
    for (size_t offset = 0; offset < length;) {
        ssize_t written = write(ends[1], line + offset, length - offset);
        if (written < 0 && errno == EINTR)
            continue;
        if (written <= 0)
            return 1;
        offset += (size_t)written;
    }
    if (close(ends[1]) != 0)
        return 1;
    int status;
    pid_t waited;
    do {
        waited = waitpid(child, &status, 0);
    } while (waited < 0 && errno == EINTR);
    return !(waited == child && WIFEXITED(status) && WEXITSTATUS(status) == 0);
}
