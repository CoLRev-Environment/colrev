Setup part 2: Git and SSH
-------------------------------------------

Before installing and using CoLRev, complete the Git and SSH setup below (using the shell / ``Ctrl``\ +\ ``Alt``\ +\ ``T``):

Git configuration
^^^^^^^^^^^^^^^^^

Install Git and configure your name, email, and credential helper:

::

   sudo apt update && sudo apt install git
   git config --global user.name "Lisa Smith"
   git config --global user.email "lisa.smith@stud.uni-bamberg.de"
   git config --global credential.helper store

Verify that the Git configuration was correctly set up:

::

   cat ~/.gitconfig

The output should look similar to this (with your configured name and email):

::

   [user]
       name = Lisa Smith
       email = lisa.smith@stud.uni-bamberg.de
   [credential]
       helper = store

If the configuration is incorrect, please rerun the commands above.

SSH setup
^^^^^^^^^

Create an SSH key pair and register the public key at GitHub
(`steps <https://docs.github.com/en/authentication/connecting-to-github-with-ssh/generating-a-new-ssh-key-and-adding-it-to-the-ssh-agent>`__).

Test the SSH connection to GitHub:

::

   ssh -T git@github.com

On success, GitHub responds with a greeting that includes your GitHub username:

::

   Hi USERNAME! You've successfully authenticated, but GitHub does not provide shell access.
