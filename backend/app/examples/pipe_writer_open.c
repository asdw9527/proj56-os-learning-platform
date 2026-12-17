#include <stdio.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

int main(void) {
    char message[128];
    if (!fgets(message, sizeof message, stdin))
        return 1;
    size_t size = strcspn(message, "\n");

    int ends[2];
    if (pipe(ends) != 0)
        return 1;
    pid_t child = fork();
    if (child < 0)
        return 1;
    if (child == 0) {
        /* Leaving ends[1] open here prevents the final read from seeing EOF. */
        char buffer[128];
        ssize_t count;
        printf("RECV=");
        while ((count = read(ends[0], buffer, sizeof buffer)) > 0) {
            if (fwrite(buffer, 1, (size_t)count, stdout) != (size_t)count)
                return 1;
        }
        close(ends[0]);
        close(ends[1]);
        puts("");
        return count < 0;
    }

    close(ends[0]);
    if (size && write(ends[1], message, size) != (ssize_t)size)
        return 1;
    close(ends[1]);
    int status;
    if (waitpid(child, &status, 0) != child)
        return 1;
    return !WIFEXITED(status) || WEXITSTATUS(status);
}
