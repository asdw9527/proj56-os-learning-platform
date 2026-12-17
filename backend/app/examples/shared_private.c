#include <stdio.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <unistd.h>

int main(void) {
    int number;
    if (scanf("%d", &number) != 1)
        return 1;
    int *value = mmap(NULL, sizeof *value, PROT_READ | PROT_WRITE,
                      MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (value == MAP_FAILED)
        return 1;
    *value = number;
    pid_t child = fork();
    if (child < 0)
        return 1;
    if (child == 0) {
        *value = number * 2;
        return 0;
    }
    int status;
    if (waitpid(child, &status, 0) != child || !WIFEXITED(status) || WEXITSTATUS(status))
        return 1;
    printf("SHARED=%d\n", *value);
    return munmap(value, sizeof *value) != 0;
}
