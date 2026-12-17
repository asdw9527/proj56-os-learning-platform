#include <pthread.h>
#include <stdio.h>

static int counter;

static void *worker(void *arg) {
    const int iterations = *(const int *)arg;
    for (int i = 0; i < iterations; i++) {
        // 观察两个线程同时更新同一变量时的行为。
        counter++;
    }
    return NULL;
}

int main(void) {
    int iterations;
    if (scanf("%d", &iterations) != 1 || iterations < 1 || iterations > 10000)
        return 1;
    pthread_t workers[2];
    for (int i = 0; i < 2; i++)
        if (pthread_create(&workers[i], NULL, worker, &iterations) != 0)
            return 1;
    for (int i = 0; i < 2; i++)
        if (pthread_join(workers[i], NULL) != 0)
            return 1;
    printf("COUNT=%d\n", counter);
    return 0;
}
