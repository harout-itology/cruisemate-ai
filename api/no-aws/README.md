Empty on purpose. The API container mounts this folder as its AWS settings
when `AWS_DIR` is not set in `.env`, so on the server the container uses the
EC2 instance's IAM role. On a laptop, set `AWS_DIR` to your `~/.aws` folder.
