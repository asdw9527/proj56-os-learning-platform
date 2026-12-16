#include <pthread.h>
#include <stdio.h>

struct lock_pair {
    pthread_mutex_t *first;
    pthread_mutex_t *second;
    const char *message;
};

static pthread_mutex_t lock_a = PTHREAD_MUTEX_INITIALIZER;
static pthread_mutex_t lock_b = PTHREAD_MUTEX_INITIALIZER;
static pthread_barrier_t first_locks_held;

static void *worker(void *arg) {
    const struct lock_pair *pair = arg;
    pthread_mutex_lock(pair->first);
    puts(pair->message);
    fflush(stdout);

    /* Both threads hold their first lock before either tries the second. */
    pthread_barrier_wait(&first_locks_held);
    pthread_mutex_lock(pair->second);
    pthread_mutex_unlock(pair->second);
    pthread_mutex_unlock(pair->first);
    return NULL;
}

int main(void) {
    struct lock_pair a_then_b = {&lock_a, &lock_b, "A held, waiting for B"};
    struct lock_pair b_then_a = {&lock_b, &lock_a, "B held, waiting for A"};
    pthread_t first_worker, second_worker;
    if (pthread_barrier_init(&first_locks_held, NULL, 2) != 0)
        return 1;
    if (pthread_create(&first_worker, NULL, worker, &a_then_b) != 0)
        return 1;
    if (pthread_create(&second_worker, NULL, worker, &b_then_a) != 0)
        return 1;
    pthread_join(first_worker, NULL);
    pthread_join(second_worker, NULL);
    pthread_barrier_destroy(&first_locks_held);
    return 0;
}
