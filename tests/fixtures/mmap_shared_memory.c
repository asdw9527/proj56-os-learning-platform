#include <stdio.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <unistd.h>

int main(void) {
    int number;
    if (scanf("%d", &number) != 1 || number < -1000 || number > 1000)
        return 1;
    int *shared = mmap(NULL, sizeof *shared, PROT_READ | PROT_WRITE,
                       MAP_SHARED | MAP_ANONYMOUS, -1, 0);
    if (shared == MAP_FAILED)
        return 1;
    *shared = number;
    pid_t child = fork();
    if (child == 0) {
        *shared *= 2;
        _exit(0);
    }
    int status;
    if (child < 0 || waitpid(child, &status, 0) != child ||
        !WIFEXITED(status) || WEXITSTATUS(status) != 0) {
        munmap(shared, sizeof *shared);
        return 1;
    }
    int result = *shared;
    if (munmap(shared, sizeof *shared) != 0)
        return 1;
    printf("SHARED=%d\n", result);
    return 0;
}
