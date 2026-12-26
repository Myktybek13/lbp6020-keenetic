"""Applies the job queue changes to CUPS 2.4.21 tools/ippeveprinter.c (argument: file path)."""
import re, sys
p = sys.argv[1]; s = open(p).read()
def sub(old, new, count=1):
    global s
    assert s.count(old) == count, (s.count(old), old[:90])
    s = s.replace(old, new)
sub("  ippeve_printer_t	*printer;	/* Printer */\n};",
    "  ippeve_printer_t	*printer;	/* Printer */\n  volatile pid_t	pid;		/* Running print command */\n};")
sub("static void		clean_jobs(ippeve_printer_t *printer);",
    "static void		clean_jobs(ippeve_printer_t *printer);\nstatic void		stop_job(ippeve_job_t *job);\nstatic int		low_memory(void);")
# queue instead of one job at a time
sub("""  if (client->printer->active_job &&
      client->printer->active_job->state < IPP_JSTATE_CANCELED)
  {
   /*
    * Only accept a single job at a time...
    */
""", """  int queued = 0;
  for (job = (ippeve_job_t *)cupsArrayFirst(client->printer->jobs); job; job = (ippeve_job_t *)cupsArrayNext(client->printer->jobs))
    queued += job->state < IPP_JSTATE_CANCELED;
  if (queued >= 20)
  {
""")
sub("""  cupsArrayAdd(client->printer->jobs, job);
  client->printer->active_job = job;
""", """  cupsArrayAdd(client->printer->jobs, job);
""")
sub("""  job->state          = IPP_JSTATE_PROCESSING;
  job->printer->state = IPP_PSTATE_PROCESSING;
  job->processing     = time(NULL);

  while (job->printer->state_reasons & IPPEVE_PREASON_MEDIA_EMPTY)
  {
    job->printer->state_reasons |= IPPEVE_PREASON_MEDIA_NEEDED;

    sleep(1);
  }

  job->printer->state_reasons &= (ippeve_preason_t)~IPPEVE_PREASON_MEDIA_NEEDED;
""", """  for (;;)
  {
   /*
    * Wait for our turn: strictly one job at a time, in job-id order...
    */

    ippeve_job_t	*other;		/* Other job */
    int			wait_turn;	/* Not our turn yet? */

    _cupsRWLockWrite(&(job->printer->rwlock));
    if (job->cancel && job->state < IPP_JSTATE_CANCELED)
    {
      job->state     = IPP_JSTATE_CANCELED;
      job->completed = time(NULL);
    }
    if (job->state >= IPP_JSTATE_CANCELED)
    {
      if (job->filename && !KeepFiles)
        unlink(job->filename);
      _cupsRWUnlock(&(job->printer->rwlock));
      return (NULL);
    }
    wait_turn = job->printer->active_job != NULL;
    for (other = (ippeve_job_t *)cupsArrayFirst(job->printer->jobs); other && !wait_turn; other = (ippeve_job_t *)cupsArrayNext(job->printer->jobs))
      wait_turn = other->id < job->id && other->state == IPP_JSTATE_PENDING;
    if (!wait_turn)
    {
      job->printer->active_job    = job;
      job->printer->state_reasons = IPPEVE_PREASON_NONE;
      job->state                  = IPP_JSTATE_PROCESSING;
      job->printer->state         = IPP_PSTATE_PROCESSING;
      job->processing             = time(NULL);
      _cupsRWUnlock(&(job->printer->rwlock));
      break;
    }
    _cupsRWUnlock(&(job->printer->rwlock));
    usleep(200000);
  }
""")
sub("""     /*
      * Free memory used for environment...
      */

      while (myenvc > 0)
	free(myenvp[-- myenvc]);

     /*
      * Close the output file in the parent process...
      */
""", """     /*
      * Free memory used for environment...
      */

      job->pid = pid;
      if (job->cancel)
        kill(pid, SIGTERM);

      while (myenvc > 0)
	free(myenvp[-- myenvc]);

     /*
      * Close the output file in the parent process...
      */
""")
sub("""#  endif /* HAVE_WAITPID */
    }
#endif /* _WIN32 */
""", """#  endif /* HAVE_WAITPID */
      job->pid = 0;
    }
#endif /* _WIN32 */
""")
sub("""  job->completed           = time(NULL);
  job->printer->state      = IPP_PSTATE_IDLE;
  job->printer->active_job = NULL;
""", """  if (job->filename && !KeepFiles)
    unlink(job->filename);		/* Spool is in RAM, free it now */

  _cupsRWLockWrite(&(job->printer->rwlock));
  job->printer->state      = IPP_PSTATE_IDLE;
  job->printer->active_job = NULL;
  job->completed           = time(NULL);
  _cupsRWUnlock(&(job->printer->rwlock));
""")
# cancel
sub("""	if (job->state == IPP_JSTATE_PROCESSING ||
	    (job->state == IPP_JSTATE_HELD && job->fd >= 0))
        {
          job->cancel = 1;
	}
	else
	{
	  client->printer->active_job = NULL;

	  job->state     = IPP_JSTATE_CANCELED;
	  job->completed = time(NULL);
	}
""", """	stop_job(job);
""")
a = s.index("  if ((job = client->printer->active_job) != NULL)\n  {\n   /*\n    * See if the job is already completed")
b = s.index("  respond_ipp(client, IPP_STATUS_OK, NULL);", a)
s = s[:a] + """  ipp_attribute_t *user = ippFindAttribute(client->request, "requesting-user-name", IPP_TAG_NAME);
  const char *username = user ? ippGetString(user, 0, NULL) : "anonymous";

  for (job = (ippeve_job_t *)cupsArrayFirst(client->printer->jobs); job; job = (ippeve_job_t *)cupsArrayNext(client->printer->jobs))
  {
    if (job->state < IPP_JSTATE_CANCELED && job->username && !strcmp(job->username, username))
      stop_job(job);
  }

""" + s[b:]
# history
sub("""  for (job = (ippeve_job_t *)cupsArrayFirst(printer->jobs);
       job;
       job = (ippeve_job_t *)cupsArrayNext(printer->jobs))
  {
    if (job->completed && job->completed < cleantime)
    {
      cupsArrayRemove(printer->jobs, job);
      delete_job(job);
    }
    else
    {
      break;
    }
  }
""", """  for (job = (ippeve_job_t *)cupsArrayFirst(printer->jobs);
       job;
       job = (ippeve_job_t *)cupsArrayNext(printer->jobs))
  {
    if (job->state == IPP_JSTATE_HELD && job->fd < 0 && job->created < cleantime - 540)
    {
     /*
      * Create-Job without a document for 10 minutes...
      */

      job->state     = IPP_JSTATE_ABORTED;
      job->completed = time(NULL);
    }
    else if (job->completed && job->completed < cleantime)
    {
      cupsArrayRemove(printer->jobs, job);
      delete_job(job);
    }
  }
""")
sub("""  while ((bytes = httpRead2(client->http, buffer, sizeof(buffer))) > 0)
  {
    if (write(job->fd, buffer, (size_t)bytes) < bytes)
    {
      int error = errno;		/* Write error */
""", """  size_t total = 0;			/* Bytes received */
  while ((bytes = httpRead2(client->http, buffer, sizeof(buffer))) > 0)
  {
    int full = (total >> 18) != ((total + (size_t)bytes) >> 18) && low_memory();
    total += (size_t)bytes;
    if (full || write(job->fd, buffer, (size_t)bytes) < bytes)
    {
      int error = full ? ENOSPC : errno;	/* Write error */
""")
sub("""/*
 * 'compare_jobs()'""", """/*
 * 'stop_job()' - Cancel a job.  The printer must be locked for writing.
 */

static void
stop_job(ippeve_job_t *job)		/* I - Job */
{
  if (job->state == IPP_JSTATE_PROCESSING || (job->state == IPP_JSTATE_HELD && job->fd >= 0))
  {
    job->cancel = 1;
    if (job->pid > 0)
      kill(job->pid, SIGTERM);
  }
  else if (job->state < IPP_JSTATE_CANCELED)
  {
    job->state     = IPP_JSTATE_CANCELED;
    job->completed = time(NULL);
  }
}


/*
 * 'low_memory()' - Is there too little RAM left to spool more data?
 */

static int				/* O - 1 if below 40 MiB, 0 otherwise */
low_memory(void)
{
  FILE	*fp = fopen("/proc/meminfo", "r");
  char	line[128];
  long	kb = -1;

  if (!fp)
    return (0);
  while (kb < 0 && fgets(line, sizeof(line), fp))
    sscanf(line, "MemAvailable: %ld", &kb);
  fclose(fp);
  return (kb >= 0 && kb < 40960);
}


/*
 * 'compare_jobs()'""")
sub('"queued-job-count", printer->active_job && printer->active_job->state < IPP_JSTATE_CANCELED);', '"queued-job-count", queued_jobs(printer));')
sub("static int		low_memory(void);", "static int		low_memory(void);\nstatic int		queued_jobs(ippeve_printer_t *printer);")
sub("""/*
 * 'low_memory()'""", """/*
 * 'queued_jobs()' - Count unfinished jobs.  The printer must be locked.
 */

static int				/* O - Number of jobs */
queued_jobs(ippeve_printer_t *printer)	/* I - Printer */
{
  int i, n = 0;

  for (i = 0; i < cupsArrayCount(printer->jobs); i ++)
    n += ((ippeve_job_t *)cupsArrayIndex(printer->jobs, i))->state < IPP_JSTATE_CANCELED;
  return (n);
}


/*
 * 'low_memory()'""")
# This build has no TLS library, so SHA-256 is unavailable and printer-uuid became all zeros: use MD5
sub("""  cupsHashData("sha2-256", (unsigned char *)uuid_data, strlen(uuid_data), sha256, sizeof(sha256));
""", """  cupsHashData("md5", (unsigned char *)uuid_data, strlen(uuid_data), sha256, 16);
  cupsHashData("md5", sha256, 16, sha256 + 16, 16);
""")
# -n only names the printer (and keeps its UUID constant); always listen on all addresses
sub("create_listener(servername, ", "create_listener(NULL, ", 3)
open(p, "w").write(s)
