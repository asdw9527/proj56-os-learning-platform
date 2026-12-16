#include <pthread.h>
#include <stdio.h>

static pthread_mutex_t lock_a = PTHREAD_MUTEX_INITIALIZER;
static pthread_mutex_t lock_b = PTHREAD_MUTEX_INITIALIZER;
static int resource_a;
static int resource_b;

static void *worker(void *arg) {
    const int iterations = *(const int *)arg;
    for (int i = 0; i < iterations; i++) {
        pthread_mutex_lock(&lock_a);
        pthread_mutex_lock(&lock_b);
        resource_a++;
        resource_b++;
        pthread_mutex_unlock(&lock_b);
        pthread_mutex_unlock(&lock_a);
    }
    return NULL;
}

int main(void) {
    int iterations;
    if (scanf("%d", &iterations) != 1 || iterations < 1 || iterations > 1000)
        return 1;
    pthread_t workers[2];
    for (int i = 0; i < 2; i++)
        if (pthread_create(&workers[i], NULL, worker, &iterations) != 0)
            return 1;
    for (int i = 0; i < 2; i++)
        if (pthread_join(workers[i], NULL) != 0)
            return 1;
    if (resource_a != resource_b)
        return 1;
    printf("DONE=%d\n", resource_a);
    return 0;
}
