local lazypath = vim.fn.stdpath("data") .. "/lazy/lazy.nvim"
vim.opt.rtp:prepend(lazypath)
require("lazy").setup({
  {
    "AstroNvim/AstroNvim",
    import = "astronvim.plugins",
    opts = { mapleader = " ", maplocalleader = ",", update_notifications = false },
  },
  {
    "AstroNvim/astrocore",
    opts = {
      options = {
        opt = {
          relativenumber = false,
          number = true,
          spell = false,
          signcolumn = "auto",
          wrap = true,
          swapfile = false,
        },
      },
      mappings = {
        n = {
          ["<Leader>bn"] = {
            function() require("astrocore.buffer").nav(vim.v.count1) end,
            desc = "Next buffer",
          },
          ["<Leader>bb"] = {
            function() require("astrocore.buffer").nav(-vim.v.count1) end,
            desc = "Previous buffer",
          },
          ["<Leader>fw"] = {
            function() require("snacks").picker.grep { hidden = true, ignored = true } end,
            desc = "Find words in all files",
          },
        },
      },
    },
  },
  { "AstroNvim/astroui", opts = { colorscheme = "catppuccin" } },
  { "catppuccin/nvim", name = "catppuccin" },
  { "folke/snacks.nvim", opts = { image = { enabled = false } } },
  { "saghen/blink.cmp", opts = { fuzzy = { implementation = "lua" } } },
  { "nvim-treesitter/nvim-treesitter", build = false },
  { "WhoIsSethDaniel/mason-tool-installer.nvim", enabled = false },
}, {
  checker = { enabled = false },
  rocks = { enabled = false },
  pkg = { enabled = false },
  change_detection = { enabled = false },
  install = { missing = false, colorscheme = { "catppuccin", "habamax" } },
})
vim.g.asb_astro_config = true
